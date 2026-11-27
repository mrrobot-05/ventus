"""Catalog domain models: products, orders and refund requests."""

import secrets
from decimal import Decimal

from django.conf import settings
from django.db import models
from django.utils import timezone


def generate_reference() -> str:
    """Return a short, collision-resistant order reference (e.g. ``VN-A1B2C3``)."""
    return f"VN-{secrets.token_hex(3).upper()}"


class Product(models.Model):
    class Category(models.TextChoices):
        APPLIANCE = "appliance", "Appliance"
        ACCESSORY = "accessory", "Accessory"
        INSTALLATION = "installation", "Installation"

    sku = models.CharField(max_length=32, unique=True)
    name = models.CharField(max_length=200)
    category = models.CharField(max_length=20, choices=Category.choices)
    description = models.TextField(blank=True)
    price = models.DecimalField(max_digits=10, decimal_places=2)
    in_stock = models.BooleanField(default=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["name"]

    def __str__(self) -> str:
        return f"{self.sku} — {self.name}"


class Order(models.Model):
    class Status(models.TextChoices):
        PENDING = "pending", "Pending"
        DISPATCHED = "dispatched", "Dispatched"
        DELIVERED = "delivered", "Delivered"
        CANCELLED = "cancelled", "Cancelled"

    reference = models.CharField(max_length=16, unique=True, default=generate_reference)
    customer = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="orders"
    )
    product = models.ForeignKey(Product, on_delete=models.PROTECT, related_name="orders")
    quantity = models.PositiveIntegerField(default=1)
    unit_price = models.DecimalField(max_digits=10, decimal_places=2)
    total = models.DecimalField(
        max_digits=12, decimal_places=2, editable=False, default=Decimal("0.00")
    )
    status = models.CharField(max_length=20, choices=Status.choices, default=Status.PENDING)
    carrier = models.CharField(max_length=80, blank=True)
    tracking_number = models.CharField(max_length=80, blank=True)
    shipping_address = models.TextField()
    placed_at = models.DateTimeField(default=timezone.now)
    delivered_at = models.DateTimeField(null=True, blank=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-placed_at"]
        indexes = [
            models.Index(fields=["customer", "status"], name="ord_cust_status_idx"),
            models.Index(fields=["status", "-placed_at"], name="ord_status_placed_idx"),
        ]
        constraints = [
            models.CheckConstraint(
                condition=models.Q(quantity__gte=1), name="order_quantity_gte_one"
            ),
        ]

    def __str__(self) -> str:
        return f"{self.reference} · {self.product_name} ({self.status})"

    @property
    def product_name(self) -> str:
        """The current product name; follows the product if it is changed."""
        return self.product.name

    def save(self, *args, **kwargs):
        """Always recompute the total; stamp delivery when a delivered order has no date."""
        self.total = (Decimal(str(self.unit_price)) * self.quantity).quantize(Decimal("0.01"))
        if self.status == self.Status.DELIVERED and self.delivered_at is None:
            self.delivered_at = timezone.now()
        return super().save(*args, **kwargs)


class RefundRequest(models.Model):
    class Status(models.TextChoices):
        PENDING = "pending", "Pending"
        APPROVED = "approved", "Approved"
        DENIED = "denied", "Denied"

    class Source(models.TextChoices):
        CUSTOMER = "customer", "Customer"
        AGENT = "agent", "Agent"
        STAFF = "staff", "Staff"

    order = models.ForeignKey(Order, on_delete=models.CASCADE, related_name="refund_requests")
    status = models.CharField(max_length=20, choices=Status.choices, default=Status.PENDING)
    reason = models.TextField()
    source = models.CharField(max_length=20, choices=Source.choices, default=Source.CUSTOMER)
    requested_at = models.DateTimeField(default=timezone.now)
    decided_at = models.DateTimeField(null=True, blank=True)
    decided_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="refund_decisions",
    )
    decision_note = models.TextField(blank=True)

    class Meta:
        ordering = ["-requested_at"]
        constraints = [
            models.UniqueConstraint(
                fields=["order"],
                condition=models.Q(status="pending"),
                name="one_pending_refund_per_order",
            ),
        ]
        indexes = [
            models.Index(fields=["status", "-requested_at"], name="ref_status_requested_idx"),
        ]

    def __str__(self) -> str:
        return f"Refund {self.order.reference} ({self.status})"

    @property
    def customer(self):
        """The customer who owns the refunded order."""
        return self.order.customer
