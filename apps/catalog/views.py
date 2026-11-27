"""Customer-facing order workspace views."""

from __future__ import annotations

from django.contrib.auth.decorators import login_required
from django.http import Http404
from django.shortcuts import render

from apps.catalog.models import Order
from apps.catalog.services import refund_eligibility
from apps.conversations.models import Conversation


@login_required
def order_list(request):
    """List the signed-in customer's orders, or every order for staff."""
    orders = Order.objects.select_related("product", "customer").prefetch_related("refund_requests")
    if not request.user.is_staff:
        orders = orders.filter(customer=request.user)

    status_filter = request.GET.get("status", "")
    if status_filter in Order.Status.values:
        orders = orders.filter(status=status_filter)
    else:
        status_filter = ""

    return render(
        request,
        "catalog/order_list.html",
        {
            "orders": orders,
            "status_filter": status_filter,
            "status_choices": Order.Status.choices,
        },
    )


@login_required
def order_detail(request, reference):
    """Show one order, its refund history and its refund eligibility."""
    order = _get_order_for_user(request.user, reference)
    refunds = order.refund_requests.select_related("decided_by")
    conversation = Conversation.objects.filter(order=order).select_related("customer").first()
    return render(
        request,
        "catalog/order_detail.html",
        {
            "order": order,
            "refunds": refunds,
            "eligibility": refund_eligibility(order),
            "conversation": conversation,
        },
    )


def _get_order_for_user(user, reference):
    """Return an order by reference, or raise 404 for a non-owner customer."""
    order = Order.objects.select_related("product", "customer").filter(reference=reference).first()
    if order is None or not (user.is_staff or order.customer_id == user.pk):
        raise Http404("No order matches this reference.")
    return order
