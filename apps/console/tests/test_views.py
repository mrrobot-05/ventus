"""View tests for the staff-only console."""

from __future__ import annotations

from datetime import timedelta
from urllib.parse import quote

from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from apps.agents.tests.factories import (
    make_conversation,
    make_order,
    make_product,
    make_refund,
    make_user,
)
from apps.catalog.models import Order, RefundRequest
from apps.conversations.models import AgentEvent, AgentRun, Conversation


class ConsoleViewTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.staff = make_user(username="console-staff", is_staff=True)
        cls.customer = make_user(username="console-customer", first_name="Ada", last_name="Buyer")
        cls.product = make_product(sku="CON-SKU-1", name="Console Split AC")
        cls.order = make_order(customer=cls.customer, product=cls.product, reference="VN-CON-1")
        cls.dashboard_url = reverse("console_dashboard")
        cls.refunds_url = reverse("console_refunds")
        cls.orders_url = reverse("console_orders")

    def extra_order(self, reference, status=Order.Status.DELIVERED):
        return make_order(
            customer=self.customer,
            product=self.product,
            reference=reference,
            status=status,
        )

    def make_run(self, conversation, **kwargs):
        defaults = {
            "conversation": conversation,
            "kind": AgentRun.Kind.SUPPORT,
            "status": AgentRun.Status.SUCCEEDED,
            "provider": "openai",
            "model": "gpt-console-test",
            "started_at": timezone.now(),
        }
        defaults.update(kwargs)
        return AgentRun.objects.create(**defaults)

    # Access control -----------------------------------------------------

    def test_anonymous_console_pages_redirect_to_login(self):
        run = self.make_run(make_conversation(order=self.order))
        urls = [
            self.dashboard_url,
            self.refunds_url,
            self.orders_url,
            reverse("console_run_detail", args=[run.pk]),
        ]

        for url in urls:
            with self.subTest(url=url):
                response = self.client.get(url)
                self.assertRedirects(
                    response,
                    reverse("login") + "?next=" + quote(url),
                    fetch_redirect_response=False,
                )

    def test_non_staff_console_pages_redirect_to_login(self):
        self.client.force_login(self.customer)
        urls = [self.dashboard_url, self.refunds_url, self.orders_url]

        for url in urls:
            with self.subTest(url=url):
                response = self.client.get(url)
                self.assertRedirects(
                    response,
                    reverse("login") + "?next=" + quote(url),
                    fetch_redirect_response=False,
                )

    def test_non_staff_cannot_view_run_detail(self):
        run = self.make_run(make_conversation(order=self.order))
        url = reverse("console_run_detail", args=[run.pk])
        self.client.force_login(self.customer)

        response = self.client.get(url)

        self.assertRedirects(
            response,
            reverse("login") + "?next=" + quote(url),
            fetch_redirect_response=False,
        )
        self.assertTemplateNotUsed(response, "console/run_detail.html")

    # Dashboard ----------------------------------------------------------

    def test_staff_dashboard_renders_counts_and_latest_records(self):
        self.client.force_login(self.staff)
        now = timezone.now()
        noon_today = now.replace(hour=12, minute=0, second=0, microsecond=0)
        other_order = self.extra_order("VN-CON-2")
        older_refund = make_refund(order=self.order, requested_at=now - timedelta(hours=2))
        newer_refund = make_refund(order=other_order, requested_at=now - timedelta(minutes=5))
        open_conversation = make_conversation(order=self.order, status=Conversation.Status.OPEN)
        make_conversation(order=other_order, status=Conversation.Status.RESOLVED)
        today_run = self.make_run(
            open_conversation,
            started_at=noon_today,
            finished_at=noon_today + timedelta(seconds=2),
        )
        failed_run = self.make_run(
            open_conversation,
            kind=AgentRun.Kind.MANAGER,
            status=AgentRun.Status.FAILED,
            started_at=now,
            finished_at=now + timedelta(seconds=3),
        )
        old_failed_run = self.make_run(
            open_conversation,
            kind=AgentRun.Kind.RISK,
            status=AgentRun.Status.FAILED,
            started_at=now - timedelta(hours=26),
            finished_at=now - timedelta(hours=26) + timedelta(seconds=4),
        )

        response = self.client.get(self.dashboard_url)

        self.assertEqual(response.status_code, 200)
        self.assertTemplateUsed(response, "console/dashboard.html")
        self.assertEqual(
            response.context["stats"],
            {
                "pending_refunds": 2,
                "open_conversations": 1,
                "runs_today": 2,
                "failed_runs_24h": 1,
            },
        )
        self.assertEqual(list(response.context["pending_refunds"]), [newer_refund, older_refund])
        expected_runs = sorted(
            [today_run, failed_run, old_failed_run],
            key=lambda run: run.started_at,
            reverse=True,
        )
        self.assertEqual(list(response.context["recent_runs"]), expected_runs)
        self.assertContains(response, "VN-CON-1")
        self.assertContains(response, "VN-CON-2")

    def test_dashboard_shows_at_most_eight_pending_refunds(self):
        self.client.force_login(self.staff)
        now = timezone.now()
        refunds = []
        for index in range(9):
            order = self.extra_order(f"VN-LIST-{index}")
            refunds.append(make_refund(order=order, requested_at=now - timedelta(minutes=index)))

        response = self.client.get(self.dashboard_url)

        self.assertEqual(len(response.context["pending_refunds"]), 8)
        self.assertEqual(response.context["pending_refunds"][0], refunds[0])
        self.assertNotIn(refunds[-1], response.context["pending_refunds"])

    # Refund queue -------------------------------------------------------

    def test_refunds_default_to_pending_and_order_by_request_time(self):
        self.client.force_login(self.staff)
        now = timezone.now()
        older = make_refund(order=self.order, requested_at=now - timedelta(hours=3))
        newer_order = self.extra_order("VN-NEW-1")
        newer = make_refund(order=newer_order, requested_at=now - timedelta(hours=1))
        approved_order = self.extra_order("VN-APP-1")
        make_refund(
            order=approved_order,
            status=RefundRequest.Status.APPROVED,
            decision_note="Approved earlier",
        )

        response = self.client.get(self.refunds_url)

        self.assertEqual(response.status_code, 200)
        self.assertTemplateUsed(response, "console/refunds.html")
        self.assertEqual(response.context["status_filter"], RefundRequest.Status.PENDING)
        self.assertEqual(list(response.context["refunds"]), [newer, older])
        self.assertContains(response, "VN-NEW-1")
        self.assertNotContains(response, "VN-APP-1")
        self.assertContains(response, 'name="decision"')
        self.assertContains(response, 'minlength="5" maxlength="500"')

    def test_refunds_status_filter_and_invalid_status_fallback(self):
        self.client.force_login(self.staff)
        pending = make_refund(order=self.order)
        approved_order = self.extra_order("VN-APP-2")
        approved = make_refund(order=approved_order, status=RefundRequest.Status.APPROVED)
        denied_order = self.extra_order("VN-DEN-2")
        denied = make_refund(order=denied_order, status=RefundRequest.Status.DENIED)

        approved_response = self.client.get(
            self.refunds_url, {"status": RefundRequest.Status.APPROVED}
        )
        self.assertEqual(approved_response.context["status_filter"], "approved")
        self.assertEqual(list(approved_response.context["refunds"]), [approved])
        self.assertContains(approved_response, "VN-APP-2")
        self.assertNotContains(approved_response, "VN-CON-1")

        invalid_response = self.client.get(self.refunds_url, {"status": "not-a-status"})
        self.assertEqual(invalid_response.context["status_filter"], RefundRequest.Status.PENDING)
        self.assertEqual(list(invalid_response.context["refunds"]), [pending])
        self.assertEqual(denied.status, RefundRequest.Status.DENIED)

    def test_approve_updates_refund_and_preserves_posted_status(self):
        self.client.force_login(self.staff)
        refund = make_refund(order=self.order)
        url = reverse("console_refund_decide", args=[refund.pk])

        response = self.client.post(
            url,
            {"decision": "approved", "note": "Inspection confirmed the fault", "status": "pending"},
            follow=True,
        )

        self.assertEqual(response.redirect_chain[-1][0], f"{self.refunds_url}?status=pending")
        self.assertContains(response, "Refund VN-CON-1 was approved.")
        refund.refresh_from_db()
        self.assertEqual(refund.status, RefundRequest.Status.APPROVED)
        self.assertEqual(refund.decided_by, self.staff)
        self.assertEqual(refund.decision_note, "Inspection confirmed the fault")
        self.assertIsNotNone(refund.decided_at)

    def test_decide_refund_emits_staff_decision_event_on_conversation(self):
        self.client.force_login(self.staff)
        refund = make_refund(order=self.order)
        conversation = make_conversation(order=self.order)

        response = self.client.post(
            reverse("console_refund_decide", args=[refund.pk]),
            {"decision": "denied", "note": "No proof of damage provided"},
        )

        self.assertEqual(response.status_code, 302)
        event = conversation.events.get(type=AgentEvent.Type.DECISION)
        self.assertIsNone(event.run_id)
        self.assertEqual(
            event.payload,
            {
                "refund_id": refund.pk,
                "decision": "denied",
                "note": "No proof of damage provided",
                "source": "staff",
                "decided_by": self.staff.username,
            },
        )

    def test_deny_updates_refund_and_redirects_to_default_queue(self):
        self.client.force_login(self.staff)
        refund = make_refund(order=self.order)
        url = reverse("console_refund_decide", args=[refund.pk])

        response = self.client.post(
            url, {"decision": "denied", "note": "No proof of damage provided"}
        )

        self.assertRedirects(response, self.refunds_url)
        refund.refresh_from_db()
        self.assertEqual(refund.status, RefundRequest.Status.DENIED)
        self.assertEqual(refund.decided_by, self.staff)
        self.assertEqual(refund.decision_note, "No proof of damage provided")

    def test_invalid_note_shows_error_and_leaves_refund_pending(self):
        self.client.force_login(self.staff)
        refund = make_refund(order=self.order)
        url = reverse("console_refund_decide", args=[refund.pk])

        response = self.client.post(url, {"decision": "approved", "note": "bad"}, follow=True)

        self.assertContains(response, "Decision note must be between 5 and 500 characters.")
        refund.refresh_from_db()
        self.assertEqual(refund.status, RefundRequest.Status.PENDING)
        self.assertIsNone(refund.decided_by)
        self.assertIsNone(refund.decided_at)
        self.assertEqual(refund.decision_note, "")

    def test_already_decided_refund_cannot_be_redecided(self):
        self.client.force_login(self.staff)
        refund = make_refund(
            order=self.order,
            status=RefundRequest.Status.APPROVED,
            decided_by=self.staff,
            decided_at=timezone.now() - timedelta(hours=1),
            decision_note="Original decision",
        )
        url = reverse("console_refund_decide", args=[refund.pk])

        response = self.client.post(
            url, {"decision": "denied", "note": "Changed my mind"}, follow=True
        )

        self.assertContains(response, "Only pending refund requests can be decided.")
        refund.refresh_from_db()
        self.assertEqual(refund.status, RefundRequest.Status.APPROVED)
        self.assertEqual(refund.decision_note, "Original decision")
        self.assertEqual(refund.decided_by, self.staff)

    def test_decide_refund_rejects_get_requests(self):
        self.client.force_login(self.staff)
        refund = make_refund(order=self.order)

        response = self.client.get(reverse("console_refund_decide", args=[refund.pk]))

        self.assertEqual(response.status_code, 405)

    # Orders -------------------------------------------------------------

    def test_orders_list_shows_all_orders_and_status_filter(self):
        self.client.force_login(self.staff)
        dispatched = self.extra_order("VN-DIS-1", status=Order.Status.DISPATCHED)
        make_refund(order=dispatched)

        all_response = self.client.get(self.orders_url)
        self.assertEqual(all_response.status_code, 200)
        self.assertTemplateUsed(all_response, "console/orders.html")
        self.assertEqual(all_response.context["status_filter"], "")
        self.assertEqual(
            {order.reference for order in all_response.context["orders"]},
            {"VN-CON-1", "VN-DIS-1"},
        )
        self.assertContains(all_response, "Ada Buyer")
        self.assertContains(all_response, "Pending")

        filtered = self.client.get(self.orders_url, {"status": "dispatched"})
        self.assertEqual(filtered.context["status_filter"], "dispatched")
        self.assertEqual(list(filtered.context["orders"]), [dispatched])
        self.assertNotContains(filtered, "VN-CON-1")

        invalid = self.client.get(self.orders_url, {"status": "bogus"})
        self.assertEqual(invalid.context["status_filter"], "")
        self.assertEqual(
            {order.reference for order in invalid.context["orders"]}, {"VN-CON-1", "VN-DIS-1"}
        )

    # Run traces ---------------------------------------------------------

    def test_run_detail_renders_metadata_events_and_payloads(self):
        self.client.force_login(self.staff)
        conversation = make_conversation(order=self.order)
        now = timezone.now()
        run = self.make_run(
            conversation,
            started_at=now,
            finished_at=now + timedelta(milliseconds=1500),
            input_tokens=120,
            output_tokens=30,
        )
        AgentEvent.objects.create(
            conversation=conversation,
            run=run,
            type=AgentEvent.Type.TOOL_CALL,
            payload={"tool": "issue_refund", "approved": True, "amount": "120.00"},
        )
        AgentEvent.objects.create(
            conversation=conversation,
            run=run,
            type=AgentEvent.Type.RUN_FINISHED,
            payload={"tokens": 150},
        )
        url = reverse("console_run_detail", args=[run.pk])

        response = self.client.get(url)

        self.assertEqual(response.status_code, 200)
        self.assertTemplateUsed(response, "console/run_detail.html")
        self.assertEqual(response.context["run"].pk, run.pk)
        self.assertEqual(response.context["duration"], 1500)
        self.assertEqual(len(response.context["rows"]), 2)
        self.assertIn('"tool": "issue_refund"', response.context["rows"][0]["payload_json"])
        self.assertIn('"tokens": 150', response.context["rows"][1]["payload_json"])
        self.assertContains(response, "openai")
        self.assertContains(response, "gpt-console-test")
        self.assertContains(response, "1500 ms")
        self.assertContains(response, "issue_refund")
        self.assertContains(response, reverse("conversation", args=[self.order.reference]))
        self.assertContains(response, self.dashboard_url)

    def test_run_detail_returns_404_for_missing_run(self):
        self.client.force_login(self.staff)

        response = self.client.get(reverse("console_run_detail", args=[999999]))

        self.assertEqual(response.status_code, 404)

    # Navigation ---------------------------------------------------------

    def test_nav_shows_console_and_admin_only_to_staff(self):
        console_link = f'href="{self.dashboard_url}">Console</a>'
        admin_link = 'href="/admin/">Admin</a>'

        anonymous = self.client.get(reverse("home"))
        self.assertContains(anonymous, 'href="/orders/">Orders</a>')
        self.assertNotContains(anonymous, console_link)
        self.assertNotContains(anonymous, admin_link)

        self.client.force_login(self.customer)
        customer = self.client.get(reverse("home"))
        self.assertNotContains(customer, console_link)
        self.assertNotContains(customer, admin_link)

        self.client.force_login(self.staff)
        staff = self.client.get(reverse("home"))
        self.assertContains(staff, console_link)
        self.assertContains(staff, admin_link)
