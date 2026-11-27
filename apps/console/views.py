"""Staff-only console views for refunds, orders and agent run traces."""

from __future__ import annotations

import json
from datetime import timedelta

from django.contrib import messages
from django.contrib.auth.decorators import user_passes_test
from django.http import HttpRequest, HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_POST

from apps.catalog.models import Order, RefundRequest
from apps.catalog.services import record_refund_decision
from apps.conversations.models import AgentEvent, AgentRun, Conversation

staff_required = user_passes_test(
    lambda user: user.is_active and user.is_staff,
    login_url="login",
)

PENDING_REFUNDS_LIMIT = 8
RECENT_RUNS_LIMIT = 10


def _filter_status(request: HttpRequest, model, default: str) -> str:
    """Return a valid status from the query string, or ``default``."""
    status = request.GET.get("status", default)
    return status if status in model.Status.values else default


@staff_required
def dashboard(request: HttpRequest) -> HttpResponse:
    """Show queue counts, the newest pending refunds and the newest agent runs."""
    stats = {
        "pending_refunds": RefundRequest.objects.filter(
            status=RefundRequest.Status.PENDING
        ).count(),
        "open_conversations": Conversation.objects.filter(status=Conversation.Status.OPEN).count(),
        "runs_today": AgentRun.objects.filter(started_at__date=timezone.localdate()).count(),
        "failed_runs_24h": AgentRun.objects.filter(
            status=AgentRun.Status.FAILED,
            started_at__gte=timezone.now() - timedelta(hours=24),
        ).count(),
    }
    pending_refunds = (
        RefundRequest.objects.filter(status=RefundRequest.Status.PENDING)
        .select_related("order__customer", "order__product")
        .order_by("-requested_at")[:PENDING_REFUNDS_LIMIT]
    )
    recent_runs = AgentRun.objects.select_related(
        "conversation__order", "conversation__customer"
    ).order_by("-started_at")[:RECENT_RUNS_LIMIT]
    return render(
        request,
        "console/dashboard.html",
        {
            "stats": stats,
            "pending_refunds": pending_refunds,
            "recent_runs": recent_runs,
        },
    )


@staff_required
def refunds(request: HttpRequest) -> HttpResponse:
    """List refund requests, filtered by a valid refund status (pending by default)."""
    status_filter = _filter_status(request, RefundRequest, RefundRequest.Status.PENDING)
    refunds = RefundRequest.objects.select_related("order__customer", "order__product")
    if status_filter:
        refunds = refunds.filter(status=status_filter)
    return render(
        request,
        "console/refunds.html",
        {
            "refunds": refunds.order_by("-requested_at"),
            "status_filter": status_filter,
            "status_choices": RefundRequest.Status.choices,
        },
    )


@staff_required
@require_POST
def decide_refund(request: HttpRequest, pk: int) -> HttpResponse:
    """Record a staff approval or denial and return to the refund queue."""
    refund = get_object_or_404(RefundRequest.objects.select_related("order"), pk=pk)
    target = reverse("console_refunds")
    posted_status = request.POST.get("status", "")
    if posted_status in RefundRequest.Status.values:
        target = f"{target}?status={posted_status}"

    try:
        decided = record_refund_decision(
            refund,
            decision=request.POST.get("decision"),
            note=request.POST.get("note"),
            decided_by=request.user,
        )
    except ValueError as exc:
        messages.error(request, str(exc))
    else:
        conversation = Conversation.objects.filter(order=decided.order).first()
        if conversation is not None:
            AgentEvent.objects.create(
                conversation=conversation,
                run=None,
                type=AgentEvent.Type.DECISION,
                payload={
                    "refund_id": decided.pk,
                    "decision": decided.status,
                    "note": decided.decision_note,
                    "source": "staff",
                    "decided_by": request.user.get_username(),
                },
            )
        messages.success(
            request,
            f"Refund {decided.order.reference} was {decided.get_status_display().lower()}.",
        )
    return redirect(target)


@staff_required
def orders(request: HttpRequest) -> HttpResponse:
    """List every order with its refund history, optionally filtered by status."""
    status_filter = _filter_status(request, Order, "")
    orders = Order.objects.select_related("customer", "product").prefetch_related("refund_requests")
    if status_filter:
        orders = orders.filter(status=status_filter)
    return render(
        request,
        "console/orders.html",
        {
            "orders": orders,
            "status_filter": status_filter,
            "status_choices": Order.Status.choices,
        },
    )


@staff_required
def run_detail(request: HttpRequest, pk: int) -> HttpResponse:
    """Show an agent run's metadata and its ordered, pretty-printed event trace."""
    run = get_object_or_404(
        AgentRun.objects.select_related(
            "conversation__order__product",
            "conversation__customer",
        ),
        pk=pk,
    )
    rows = [
        {"event": event, "payload_json": json.dumps(event.payload, indent=2)}
        for event in run.events.order_by("id")
    ]
    return render(
        request,
        "console/run_detail.html",
        {"run": run, "rows": rows, "duration": run.duration_ms},
    )
