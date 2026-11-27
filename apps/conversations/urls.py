"""URLs for the per-order customer chat page and its API."""

from django.urls import path

from apps.conversations import views

urlpatterns = [
    path("", views.conversation_detail, name="conversation"),
    path("messages/", views.post_message, name="conversation_message"),
    path("events/", views.event_stream, name="conversation_events"),
]
