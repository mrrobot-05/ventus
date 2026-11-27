"""Simple admin registrations for the catalog models."""

from django.contrib import admin

from apps.catalog.models import Order, Product, RefundRequest


@admin.register(Product)
class ProductAdmin(admin.ModelAdmin):
    list_display = ("sku", "name", "category", "price", "in_stock")
    search_fields = ("name", "sku")
    list_filter = ("category", "in_stock")


@admin.register(Order)
class OrderAdmin(admin.ModelAdmin):
    list_display = ("reference", "customer", "product_name", "status", "total", "placed_at")
    search_fields = ("reference", "customer__username", "product__name")
    list_filter = ("status",)
    date_hierarchy = "placed_at"
    readonly_fields = ("total", "updated_at")


@admin.register(RefundRequest)
class RefundRequestAdmin(admin.ModelAdmin):
    list_display = ("order", "status", "source", "requested_at", "decided_at")
    list_filter = ("status", "source")
    search_fields = ("order__reference",)
