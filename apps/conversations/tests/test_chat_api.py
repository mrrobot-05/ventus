"""Tests for the chat page, message API and SSE event endpoint."""

from __future__ import annotations

import json
from unittest.mock import patch
from urllib.parse import quote

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse

from apps.agents.tests.factories import make_conversation, make_order
from apps.conversations.models import AgentEvent, AgentRun, Conversation
from apps.conversations.models import Message as StoredMessage


class ChatApiTests(TestCase):
    def setUp(self):
        user_model = get_user_model()
        self.owner = user_model.objects.create_user(username="chat-owner", password="test-pass-123")
        self.other = user_model.objects.create_user(username="chat-other", password="test-pass-123")
        self.staff = user_model.objects.create_user(
            username="chat-staff", password="test-pass-123", is_staff=True
        )
        self.order = make_order(customer=self.owner)
        self.conversation = make_conversation(self.order)
        self.detail_url = reverse("conversation", kwargs={"reference": self.order.reference})
        self.messages_url = reverse(
            "conversation_message", kwargs={"reference": self.order.reference}
        )
        self.events_url = reverse("conversation_events", kwargs={"reference": self.order.reference})

    def test_anonymous_visitor_is_redirected_to_login(self):
        response = self.client.get(self.detail_url)
        self.assertRedirects(
            response,
            reverse("login") + "?next=" + quote(self.detail_url),
            fetch_redirect_response=False,
        )

    def test_owner_can_view_the_chat_page(self):
        self.client.force_login(self.owner)

        response = self.client.get(self.detail_url)

        self.assertEqual(response.status_code, 200)
        self.assertTemplateUsed(response, "conversations/conversation.html")
        self.assertEqual(response.context["conversation"].pk, self.conversation.pk)
        self.assertIn("messages", response.context)
        self.assertIn("runs", response.context)
        self.assertIn("provider_configured", response.context)
        self.assertContains(response, self.order.reference)

    def test_other_customer_is_denied_but_staff_can_view(self):
        self.client.force_login(self.other)
        self.assertEqual(self.client.get(self.detail_url).status_code, 404)
        self.assertEqual(self.client.get(self.events_url).status_code, 404)

        self.client.force_login(self.staff)
        self.assertEqual(self.client.get(self.detail_url).status_code, 200)
        self.assertEqual(self.client.get(self.events_url).status_code, 200)

    @patch("apps.conversations.views.start_support_turn_async")
    def test_form_post_creates_message_starts_turn_and_redirects(self, start_async):
        self.client.force_login(self.owner)

        response = self.client.post(self.messages_url, {"message": "  Please help with my AC.  "})

        self.assertRedirects(response, self.detail_url)
        message = self.conversation.messages.get()
        self.assertEqual(message.content, "Please help with my AC.")
        self.assertEqual(message.role, StoredMessage.Role.CUSTOMER)
        start_async.assert_called_once_with(self.conversation.pk)

    @patch("apps.conversations.views.start_support_turn_async")
    def test_json_post_returns_202_with_created_message(self, start_async):
        self.client.force_login(self.owner)

        response = self.client.post(
            self.messages_url,
            data=json.dumps({"message": "Can I get a refund?"}),
            content_type="application/json",
        )

        self.assertEqual(response.status_code, 202)
        message = self.conversation.messages.get()
        self.assertEqual(
            response.json(),
            {
                "ok": True,
                "message_id": message.pk,
                "content": "Can I get a refund?",
                "role": StoredMessage.Role.CUSTOMER,
            },
        )
        start_async.assert_called_once_with(self.conversation.pk)

    @patch("apps.conversations.views.start_support_turn_async")
    def test_empty_message_returns_400_json_for_both_formats(self, start_async):
        self.client.force_login(self.owner)

        for post_kwargs in (
            {"data": {"message": "   "}},
            {"data": json.dumps({"message": ""}), "content_type": "application/json"},
        ):
            with self.subTest(post_kwargs=post_kwargs):
                response = self.client.post(self.messages_url, **post_kwargs)
                self.assertEqual(response.status_code, 400)
                self.assertFalse(response.json()["ok"])
                self.assertIn("between 1 and 2000", response.json()["error"])
        self.assertFalse(StoredMessage.objects.exists())
        start_async.assert_not_called()

    def test_message_endpoint_rejects_get_requests(self):
        self.client.force_login(self.owner)

        response = self.client.get(self.messages_url)

        self.assertEqual(response.status_code, 405)
        self.assertFalse(StoredMessage.objects.exists())

    @patch("apps.conversations.views.STREAM_GRACE_SECONDS", 0)
    def test_event_stream_replays_events_and_stops_after_completion(self):
        self.client.force_login(self.owner)
        first = AgentEvent.objects.create(
            conversation=self.conversation,
            type=AgentEvent.Type.RUN_STARTED,
            payload={"kind": "support"},
        )
        second = AgentEvent.objects.create(
            conversation=self.conversation,
            type=AgentEvent.Type.RUN_FINISHED,
            payload={"duration_ms": 12},
        )

        response = self.client.get(self.events_url)
        body = b"".join(response.streaming_content).decode()

        self.assertEqual(response.status_code, 200)
        self.assertTrue(response["Content-Type"].startswith("text/event-stream"))
        self.assertEqual(response["Cache-Control"], "no-cache")
        self.assertEqual(response["X-Accel-Buffering"], "no")
        self.assertIn(
            f"id: {first.pk}\nevent: run_started\ndata: " + json.dumps({"kind": "support"}), body
        )
        self.assertIn(f"id: {second.pk}\nevent: run_finished\ndata: ", body)
        self.assertEqual(body.count("id: "), 2)
        self.assertIn("event: stream_end\ndata: {}\n\n", body)
        self.assertTrue(body.rstrip().endswith("event: stream_end\ndata: {}"))

    @patch("apps.conversations.views.STREAM_GRACE_SECONDS", 0)
    def test_event_stream_honors_after_parameter_and_last_event_id_header(self):
        self.client.force_login(self.owner)
        events = [
            AgentEvent.objects.create(
                conversation=self.conversation,
                type=AgentEvent.Type.NOTE,
                payload={"text": f"note-{index}"},
            )
            for index in range(3)
        ]
        last = AgentEvent.objects.create(
            conversation=self.conversation,
            type=AgentEvent.Type.RUN_FAILED,
            payload={"error": "no provider"},
        )

        response = self.client.get(self.events_url, {"after": str(events[1].pk)})
        body = b"".join(response.streaming_content).decode()
        self.assertNotIn(f"id: {events[0].pk}", body)
        self.assertNotIn(f"id: {events[1].pk}", body)
        self.assertIn(f"id: {events[2].pk}", body)
        self.assertIn(f"id: {last.pk}", body)

        response = self.client.get(self.events_url, HTTP_LAST_EVENT_ID=str(events[2].pk))
        body = b"".join(response.streaming_content).decode()
        self.assertNotIn(f"id: {events[2].pk}", body)
        self.assertIn(f"id: {last.pk}\nevent: run_failed\ndata: ", body)
        self.assertIn("event: stream_end\ndata: {}\n\n", body)

    @patch("apps.conversations.views.STREAM_GRACE_SECONDS", 0)
    def test_event_stream_stops_on_turn_complete_when_no_run_is_running(self):
        self.client.force_login(self.owner)
        AgentEvent.objects.create(
            conversation=self.conversation,
            type=AgentEvent.Type.RUN_STARTED,
            payload={"kind": "support"},
        )
        marker = AgentEvent.objects.create(
            conversation=self.conversation,
            type=AgentEvent.Type.NOTE,
            payload={"kind": "turn_complete"},
        )

        response = self.client.get(self.events_url)
        body = b"".join(response.streaming_content).decode()

        self.assertIn(f"id: {marker.pk}\nevent: note\ndata: ", body)
        self.assertEqual(body.count("event: stream_end"), 1)
        self.assertTrue(body.rstrip().endswith("event: stream_end\ndata: {}"))
        self.assertNotIn('"reason"', body)

    @patch("apps.conversations.views.STREAM_GRACE_SECONDS", 0)
    @patch("apps.conversations.views.STREAM_POLL_SECONDS", 0.01)
    @patch("apps.conversations.views.STREAM_MAX_SECONDS", 0.1)
    def test_event_stream_ignores_nested_failure_while_manager_is_running(self):
        self.client.force_login(self.owner)
        AgentRun.objects.create(conversation=self.conversation, kind=AgentRun.Kind.MANAGER)
        failure = AgentEvent.objects.create(
            conversation=self.conversation,
            type=AgentEvent.Type.RUN_FAILED,
            payload={"error": "nested risk run failed"},
        )

        response = self.client.get(self.events_url)
        body = b"".join(response.streaming_content).decode()

        self.assertIn(f"id: {failure.pk}\nevent: run_failed\ndata: ", body)
        self.assertNotIn("event: stream_end\ndata: {}\n\n", body)
        self.assertEqual(body.count("event: stream_end"), 1)
        self.assertIn('event: stream_end\ndata: {"reason": "timeout", "running": true}\n\n', body)

    @patch("apps.conversations.views.STREAM_MAX_SECONDS", 0)
    def test_event_stream_emits_timeout_reason_when_budget_expires(self):
        self.client.force_login(self.owner)

        response = self.client.get(self.events_url)
        body = b"".join(response.streaming_content).decode()

        self.assertEqual(
            body, 'event: stream_end\ndata: {"reason": "timeout", "running": false}\n\n'
        )

    @patch("apps.conversations.views.STREAM_MAX_SECONDS", 0)
    def test_event_stream_reports_running_support_run_on_timeout(self):
        self.client.force_login(self.owner)
        AgentRun.objects.create(conversation=self.conversation, kind=AgentRun.Kind.SUPPORT)

        response = self.client.get(self.events_url)
        body = b"".join(response.streaming_content).decode()

        self.assertIn('event: stream_end\ndata: {"reason": "timeout", "running": true}\n\n', body)
        self.assertNotIn("event: stream_end\ndata: {}\n\n", body)


class LazyConversationTests(TestCase):
    """Opening any chat URL creates the conversation on demand, once."""

    def setUp(self):
        user_model = get_user_model()
        self.owner = user_model.objects.create_user(username="lazy-owner", password="test-pass-123")
        self.other = user_model.objects.create_user(username="lazy-other", password="test-pass-123")
        self.staff = user_model.objects.create_user(
            username="lazy-staff", password="test-pass-123", is_staff=True
        )
        self.order = make_order(customer=self.owner)
        self.detail_url = reverse("conversation", kwargs={"reference": self.order.reference})
        self.messages_url = reverse(
            "conversation_message", kwargs={"reference": self.order.reference}
        )
        self.events_url = reverse("conversation_events", kwargs={"reference": self.order.reference})

    @patch("apps.conversations.views.start_support_turn_async")
    def test_chat_urls_create_conversation_lazily_and_reuse_it(self, start_async):
        self.client.force_login(self.owner)

        self.assertEqual(self.client.get(self.detail_url).status_code, 200)
        conversation = Conversation.objects.get()
        self.assertEqual(conversation.order, self.order)
        self.assertEqual(conversation.customer, self.owner)

        self.assertEqual(self.client.get(self.events_url).status_code, 200)
        response = self.client.post(
            self.messages_url,
            data=json.dumps({"message": "Where is my order?"}),
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 202)
        self.assertEqual(Conversation.objects.count(), 1)
        start_async.assert_called_once_with(conversation.pk)

    def test_staff_creation_uses_order_customer_and_other_customer_is_denied(self):
        self.client.force_login(self.other)
        self.assertEqual(self.client.get(self.detail_url).status_code, 404)
        self.assertFalse(Conversation.objects.exists())

        self.client.force_login(self.staff)
        self.assertEqual(self.client.get(self.detail_url).status_code, 200)
        self.assertEqual(Conversation.objects.get().customer, self.owner)
