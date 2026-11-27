"""URLs for the customer order workspace."""

from django.urls import path

from apps.catalog import views

urlpatterns = [
    path("", views.order_list, name="order_list"),
    path("<str:reference>/", views.order_detail, name="order_detail"),
]
