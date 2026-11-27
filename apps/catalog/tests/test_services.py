"""Tests for refund rule validation of optional-looking inputs."""

from django.test import TestCase

from apps.agents.tests.factories import make_order, make_refund
from apps.catalog.models import RefundRequest
from apps.catalog.services import record_refund_decision, request_refund


class RefundValidationTests(TestCase):
    def test_missing_reason_and_note_raise_value_error(self):
        order = make_order()
        with self.assertRaises(ValueError) as caught:
            request_refund(order, None)
        self.assertIn("Refund reason", str(caught.exception))

        refund = make_refund(order=order)
        with self.assertRaises(ValueError) as caught:
            record_refund_decision(refund, decision="approved", note=None)
        self.assertIn("Decision note", str(caught.exception))
        refund.refresh_from_db()
        self.assertEqual(refund.status, RefundRequest.Status.PENDING)
