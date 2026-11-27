"""Model and refund-rule tests for the catalog app."""

import datetime as dt
from decimal import Decimal

from django.contrib.auth import get_user_model
from django.db import IntegrityError, transaction
from django.test import TestCase
from django.utils import timezone

from apps.catalog.models import Order, Product, RefundRequest
from apps.catalog.services import (
    record_refund_decision,
    refund_eligibility,
    request_refund,
)


class CatalogTestCase(TestCase):
    @classmethod
    def setUpTestData(cls):
        user_model = get_user_model()
        cls.user = user_model.objects.create_user(username="buyer", password="test-password-123")
        cls.staff = user_model.objects.create_user(username="agent", password="test-password-123")
        cls.appliance = Product.objects.create(
            sku="TEST-AP-1",
            name="Test Split AC",
            category=Product.Category.APPLIANCE,
            price=Decimal("30000.00"),
        )
        cls.accessory = Product.objects.create(
            sku="TEST-AC-1",
            name="Test Remote",
            category=Product.Category.ACCESSORY,
            price=Decimal("1000.00"),
        )
        cls.installation = Product.objects.create(
            sku="TEST-IN-1",
            name="Test Installation",
            category=Product.Category.INSTALLATION,
            price=Decimal("1500.00"),
        )

    def make_order(
        self,
        *,
        product=None,
        customer=None,
        status=Order.Status.DELIVERED,
        delivered_at=None,
        quantity=1,
        unit_price=None,
        reference=None,
    ):
        product = product or self.appliance
        if status == Order.Status.DELIVERED and delivered_at is None:
            delivered_at = timezone.now() - dt.timedelta(days=5)
        fields = {
            "customer": customer or self.user,
            "product": product,
            "quantity": quantity,
            "unit_price": unit_price if unit_price is not None else product.price,
            "status": status,
            "delivered_at": delivered_at,
            "shipping_address": "1 Test Street, Bengaluru",
        }
        if reference is not None:
            fields["reference"] = reference
        return Order.objects.create(**fields)

    def make_refund(self, order, status=RefundRequest.Status.PENDING, reason="Cooling is poor"):
        return RefundRequest.objects.create(order=order, status=status, reason=reason)


class OrderModelTests(CatalogTestCase):
    def test_total_is_computed_from_unit_price_and_quantity_on_save(self):
        order = self.make_order(unit_price=Decimal("101.25"), quantity=3)
        self.assertEqual(order.total, Decimal("303.75"))

    def test_total_is_recomputed_on_update_and_ignores_caller_value(self):
        order = self.make_order(unit_price=Decimal("100.00"), quantity=2)
        self.assertEqual(order.total, Decimal("200.00"))

        order.unit_price = Decimal("50.25")
        order.quantity = 4
        order.total = Decimal("9999.99")
        order.save()
        order.refresh_from_db()
        self.assertEqual(order.total, Decimal("201.00"))

    def test_delivered_status_stamps_delivered_at_when_empty(self):
        order = self.make_order(status=Order.Status.DELIVERED, delivered_at=None)
        self.assertIsNotNone(order.delivered_at)

    def test_explicit_historical_delivered_at_is_preserved(self):
        historical = timezone.make_aware(dt.datetime(2026, 9, 1, 12, 0))
        order = self.make_order(status=Order.Status.DELIVERED, delivered_at=historical)
        order.refresh_from_db()
        self.assertEqual(order.delivered_at, historical)

    def test_reference_must_be_unique(self):
        self.make_order(reference="VN-DUP-01")
        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                self.make_order(reference="VN-DUP-01")

    def test_product_name_property_follows_the_product(self):
        order = self.make_order()
        self.assertEqual(order.product_name, "Test Split AC")

        order.product = self.accessory
        order.unit_price = self.accessory.price
        order.save()
        order.refresh_from_db()
        self.assertEqual(order.product_name, "Test Remote")

    def test_generated_reference_has_expected_format(self):
        order = self.make_order(reference=None)
        self.assertRegex(order.reference, r"^VN-[0-9A-F]{6}$")


class RefundConstraintTests(CatalogTestCase):
    def test_only_one_pending_refund_per_order(self):
        order = self.make_order()
        self.make_refund(order, reason="A pending request")
        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                self.make_refund(order, reason="Another pending request")

    def test_approved_and_pending_refunds_can_coexist(self):
        order = self.make_order()
        self.make_refund(order, status=RefundRequest.Status.APPROVED, reason="Earlier approval")
        pending = self.make_refund(order, reason="A new pending request")
        self.assertEqual(order.refund_requests.count(), 2)
        self.assertEqual(pending.status, RefundRequest.Status.PENDING)

    def test_two_approved_refunds_can_coexist(self):
        order = self.make_order()
        self.make_refund(order, status=RefundRequest.Status.APPROVED, reason="First approval")
        self.make_refund(order, status=RefundRequest.Status.APPROVED, reason="Second approval")
        self.assertEqual(order.refund_requests.count(), 2)


class RefundEligibilityTests(CatalogTestCase):
    def test_not_delivered_is_ineligible(self):
        order = self.make_order(status=Order.Status.DISPATCHED)
        result = refund_eligibility(order)
        self.assertFalse(result.eligible)
        self.assertEqual(result.reasons, ["Order has not been delivered."])

    def test_missing_delivery_date_is_ineligible(self):
        order = self.make_order()
        Order.objects.filter(pk=order.pk).update(delivered_at=None)
        order.refresh_from_db()
        result = refund_eligibility(order)
        self.assertFalse(result.eligible)
        self.assertEqual(result.reasons, ["Delivery date is unknown."])

    def test_installation_is_non_refundable(self):
        order = self.make_order(product=self.installation)
        result = refund_eligibility(order)
        self.assertFalse(result.eligible)
        self.assertEqual(result.reasons, ["Installation services are non-refundable."])
        self.assertIsNone(result.window_days)

    def test_appliance_window_inside_and_outside(self):
        now = timezone.now()
        inside = self.make_order(
            delivered_at=now - dt.timedelta(days=29),
        )
        result = refund_eligibility(inside, now=now)
        self.assertTrue(result.eligible)
        self.assertEqual(result.window_days, 30)
        self.assertEqual(result.days_since_delivery, 29)
        self.assertIn("30-day appliance", result.reasons[0])

        outside = self.make_order(
            delivered_at=now - dt.timedelta(days=30),
        )
        result = refund_eligibility(outside, now=now)
        self.assertFalse(result.eligible)
        self.assertIn("30-day", result.reasons[0])

    def test_accessory_window_inside_and_outside(self):
        now = timezone.now()
        inside = self.make_order(
            product=self.accessory,
            delivered_at=now - dt.timedelta(days=6),
        )
        result = refund_eligibility(inside, now=now)
        self.assertTrue(result.eligible)
        self.assertEqual(result.window_days, 7)
        self.assertIn("7-day accessory", result.reasons[0])

        outside = self.make_order(
            product=self.accessory,
            delivered_at=now - dt.timedelta(days=7),
        )
        result = refund_eligibility(outside, now=now)
        self.assertFalse(result.eligible)
        self.assertIn("7-day", result.reasons[0])

    def test_existing_approved_refund_blocks_eligibility(self):
        order = self.make_order()
        self.make_refund(order, status=RefundRequest.Status.APPROVED)
        result = refund_eligibility(order)
        self.assertFalse(result.eligible)
        self.assertEqual(result.reasons, ["This order already has an approved refund."])

    def test_existing_pending_refund_blocks_eligibility(self):
        order = self.make_order()
        self.make_refund(order)
        result = refund_eligibility(order)
        self.assertFalse(result.eligible)
        self.assertEqual(result.reasons, ["A refund request is already pending."])


class RefundServiceTests(CatalogTestCase):
    def test_request_refund_creates_pending_request(self):
        order = self.make_order()
        refund = request_refund(order, "The cooling is inadequate", source="agent")
        self.assertEqual(refund.status, RefundRequest.Status.PENDING)
        self.assertEqual(refund.source, "agent")
        self.assertEqual(refund.order, order)
        self.assertIsNotNone(refund.requested_at)

    def test_request_refund_rejects_short_reason(self):
        order = self.make_order()
        with self.assertRaises(ValueError):
            request_refund(order, "too short")
        self.assertEqual(RefundRequest.objects.count(), 0)

    def test_request_refund_rejects_ineligible_order_and_creates_nothing(self):
        order = self.make_order(product=self.installation)
        with self.assertRaises(ValueError) as caught:
            request_refund(order, "Installation quality was poor")
        self.assertIn("non-refundable", str(caught.exception))
        self.assertEqual(RefundRequest.objects.count(), 0)

    def test_record_refund_decision_sets_decision_fields(self):
        order = self.make_order()
        pending = self.make_refund(order)
        approved = record_refund_decision(
            pending, decision="approved", note="Approved after review", decided_by=self.staff
        )
        approved.refresh_from_db()
        self.assertEqual(approved.status, RefundRequest.Status.APPROVED)
        self.assertIsNotNone(approved.decided_at)
        self.assertEqual(approved.decided_by, self.staff)
        self.assertEqual(approved.decision_note, "Approved after review")

        other = self.make_order()
        pending = self.make_refund(other, reason="Second request for denial")
        denied = record_refund_decision(pending, decision="denied", note="Denied after review")
        denied.refresh_from_db()
        self.assertEqual(denied.status, RefundRequest.Status.DENIED)
        self.assertIsNotNone(denied.decided_at)
        self.assertIsNone(denied.decided_by)

    def test_record_refund_decision_validates_state_note_and_decision(self):
        decided = self.make_refund(self.make_order(), status=RefundRequest.Status.APPROVED)
        with self.assertRaises(ValueError):
            record_refund_decision(decided, decision="denied", note="Valid note here")

        with self.assertRaises(ValueError):
            record_refund_decision(
                self.make_refund(self.make_order(reference="VN-R1")),
                decision="approved",
                note="bad",
            )

        with self.assertRaises(ValueError):
            record_refund_decision(
                self.make_refund(self.make_order(reference="VN-R2")),
                decision="maybe",
                note="Valid note here",
            )
