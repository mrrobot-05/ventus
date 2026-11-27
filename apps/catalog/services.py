"""Small, dependency-free refund rules shared by the seed command and tests."""

from dataclasses import dataclass, field

from django.db import transaction
from django.utils import timezone

from apps.catalog.models import Order, Product, RefundRequest

REFUND_WINDOWS = {"appliance": 30, "accessory": 7}
"""Refund window in days by product category. Installation is not refundable."""


@dataclass(frozen=True)
class EligibilityResult:
    eligible: bool
    reasons: list[str] = field(default_factory=list)
    window_days: int | None = None
    days_since_delivery: int | None = None


def _ineligible(reasons: list[str], window_days: int | None, days: int | None) -> EligibilityResult:
    return EligibilityResult(False, reasons, window_days, days)


def refund_eligibility(order: Order, *, now=None) -> EligibilityResult:
    """Explain whether an order may still have a refund requested."""
    now = now or timezone.now()
    window_days = REFUND_WINDOWS.get(order.product.category)

    if order.status != Order.Status.DELIVERED:
        return _ineligible(["Order has not been delivered."], window_days, None)
    if order.delivered_at is None:
        return _ineligible(["Delivery date is unknown."], window_days, None)

    # Compare calendar dates: delivery day counts as day one in the policy, so
    # a 7-day window covers offsets 0..6 and a 30-day window covers 0..29.
    days_since_delivery = (now.date() - order.delivered_at.date()).days

    if order.product.category == Product.Category.INSTALLATION:
        return _ineligible(["Installation services are non-refundable."], None, days_since_delivery)
    if days_since_delivery >= window_days:
        return _ineligible(
            [f"Outside the {window_days}-day {order.product.category} refund window."],
            window_days,
            days_since_delivery,
        )
    if order.refund_requests.filter(status=RefundRequest.Status.APPROVED).exists():
        return _ineligible(
            ["This order already has an approved refund."], window_days, days_since_delivery
        )
    if order.refund_requests.filter(status=RefundRequest.Status.PENDING).exists():
        return _ineligible(
            ["A refund request is already pending."], window_days, days_since_delivery
        )

    return EligibilityResult(
        True,
        [f"Within the {window_days}-day {order.product.category} refund window."],
        window_days,
        days_since_delivery,
    )


def request_refund(
    order: Order, reason: str, *, source: str = "customer", requested_at=None
) -> RefundRequest:
    """Create a pending refund request after validating the reason and eligibility."""
    reason = (reason or "").strip()
    if not 10 <= len(reason) <= 1000:
        raise ValueError("Refund reason must be between 10 and 1000 characters.")

    eligibility = refund_eligibility(order)
    if not eligibility.eligible:
        raise ValueError("; ".join(eligibility.reasons))

    with transaction.atomic():
        return RefundRequest.objects.create(
            order=order,
            status=RefundRequest.Status.PENDING,
            reason=reason,
            source=source,
            requested_at=requested_at or timezone.now(),
        )


def record_refund_decision(
    refund: RefundRequest, *, decision: str, note: str, decided_by=None
) -> RefundRequest:
    """Approve or deny a pending refund, recording who decided and when."""
    if decision not in {RefundRequest.Status.APPROVED, RefundRequest.Status.DENIED}:
        raise ValueError("Decision must be 'approved' or 'denied'.")
    note = (note or "").strip()
    if not 5 <= len(note) <= 500:
        raise ValueError("Decision note must be between 5 and 500 characters.")

    with transaction.atomic():
        locked = RefundRequest.objects.select_for_update().get(pk=refund.pk)
        if locked.status != RefundRequest.Status.PENDING:
            raise ValueError("Only pending refund requests can be decided.")
        locked.status = decision
        locked.decided_at = timezone.now()
        locked.decided_by = decided_by
        locked.decision_note = note
        locked.save(update_fields=["status", "decided_at", "decided_by", "decision_note"])
        return locked
