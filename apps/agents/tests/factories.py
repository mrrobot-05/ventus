"""Small helpers that build realistic catalog and conversation records."""

from __future__ import annotations

from decimal import Decimal
from uuid import uuid4

from django.contrib.auth import get_user_model
from django.utils import timezone

from apps.catalog.models import Order, Product, RefundRequest
from apps.conversations.models import Conversation


def make_user(**kwargs):
    """Create an isolated customer account."""
    defaults = {
        "username": f"customer-{uuid4().hex[:12]}",
        "password": "test-password-123",
    }
    defaults.update(kwargs)
    return get_user_model().objects.create_user(**defaults)


def make_product(**kwargs):
    """Create a product, defaulting to an appliance."""
    defaults = {
        "sku": f"SKU-{uuid4().hex[:10].upper()}",
        "name": "Test Appliance",
        "category": Product.Category.APPLIANCE,
        "price": Decimal("1000.00"),
    }
    defaults.update(kwargs)
    return Product.objects.create(**defaults)


def make_order(customer=None, product=None, **kwargs):
    """Create an order; delivered orders get a delivery date unless one is given."""
    customer = customer or make_user()
    product = product or make_product()
    defaults = {
        "customer": customer,
        "product": product,
        "unit_price": product.price,
        "quantity": 1,
        "status": Order.Status.DELIVERED,
        "delivered_at": timezone.now(),
        "shipping_address": "1 Test Lane, Chennai",
        "carrier": "Bluedart",
        "tracking_number": "TRACK-123",
    }
    defaults.update(kwargs)
    return Order.objects.create(**defaults)


def make_conversation(order=None, **kwargs):
    """Create a conversation for an order."""
    order = order or make_order()
    defaults = {"order": order, "customer": order.customer}
    defaults.update(kwargs)
    return Conversation.objects.create(**defaults)


def make_refund(order=None, **kwargs):
    """Create a refund request; defaults to pending and customer-sourced."""
    order = order or make_order()
    defaults = {
        "order": order,
        "status": RefundRequest.Status.PENDING,
        "reason": "The unit stopped working soon after delivery.",
        "source": RefundRequest.Source.CUSTOMER,
    }
    defaults.update(kwargs)
    return RefundRequest.objects.create(**defaults)
