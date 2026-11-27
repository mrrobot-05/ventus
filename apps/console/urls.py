"""URLs for the staff-only console."""

from django.urls import path

from apps.console import views

urlpatterns = [
    path("", views.dashboard, name="console_dashboard"),
    path("refunds/", views.refunds, name="console_refunds"),
    path("refunds/<int:pk>/decide/", views.decide_refund, name="console_refund_decide"),
    path("orders/", views.orders, name="console_orders"),
    path("runs/<int:pk>/", views.run_detail, name="console_run_detail"),
]
