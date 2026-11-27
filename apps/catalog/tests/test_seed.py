"""Tests for the demo seed management command."""

from io import StringIO

from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.test import TestCase

from apps.catalog.models import Order, Product, RefundRequest

DEMO_USERNAMES = ("staff", "rhea", "arjun", "priya", "dev")


class SeedDemoCommandTests(TestCase):
    def setUp(self):
        self.stdout = StringIO()

    def counts(self):
        return (
            get_user_model().objects.filter(username__in=DEMO_USERNAMES).count(),
            Product.objects.count(),
            Order.objects.count(),
            RefundRequest.objects.count(),
        )

    def seed(self, *args):
        call_command("seed_demo", *args, stdout=self.stdout)
        return self.stdout.getvalue()

    def test_seed_creates_expected_counts(self):
        self.seed()
        self.assertEqual(self.counts(), (5, 8, 12, 7))

    def test_seed_is_idempotent(self):
        first_output = self.seed()
        first_counts = self.counts()
        second_output = self.seed()
        self.assertEqual(self.counts(), first_counts)
        self.assertEqual(first_counts, (5, 8, 12, 7))
        self.assertIn("0 created", second_output)
        self.assertNotEqual(first_output, second_output)

    def test_staff_flags_and_default_passwords(self):
        self.seed()
        user_model = get_user_model()
        staff = user_model.objects.get(username="staff")
        self.assertTrue(staff.is_staff)
        self.assertTrue(staff.is_active)
        self.assertFalse(staff.is_superuser)
        self.assertEqual(staff.first_name, "Avery")
        self.assertEqual(staff.last_name, "Stone")
        self.assertTrue(staff.check_password("ventus-staff"))

        for username in ("rhea", "arjun", "priya", "dev"):
            customer = user_model.objects.get(username=username)
            self.assertFalse(customer.is_staff)
            self.assertFalse(customer.is_superuser)
            self.assertTrue(customer.check_password("ventus-demo"))

    def test_exactly_one_pending_refund_on_a_delivered_order(self):
        self.seed()
        pending = RefundRequest.objects.filter(status=RefundRequest.Status.PENDING)
        self.assertEqual(pending.count(), 1)
        self.assertEqual(pending.get().order.status, Order.Status.DELIVERED)

    def test_seeded_refund_history_is_chronological(self):
        self.seed()
        for refund in RefundRequest.objects.select_related("order"):
            with self.subTest(reference=refund.order.reference, reason=refund.reason):
                self.assertGreaterEqual(refund.requested_at, refund.order.placed_at)
                if refund.order.delivered_at is not None:
                    self.assertGreaterEqual(refund.requested_at, refund.order.delivered_at)
                if refund.decided_at is not None:
                    self.assertGreaterEqual(refund.decided_at, refund.requested_at)

    def test_reset_rebuilds_the_same_counts(self):
        self.seed()
        before = self.counts()
        output = self.seed("--reset")
        self.assertIn("Demo data reset.", output)
        self.assertEqual(self.counts(), before)
        self.assertEqual(before, (5, 8, 12, 7))
