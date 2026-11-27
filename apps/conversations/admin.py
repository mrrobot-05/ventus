"""Simple admin registrations for the conversation models."""

from django.contrib import admin

from apps.conversations.models import AgentEvent, AgentRun, Conversation, Message


@admin.register(Conversation)
class ConversationAdmin(admin.ModelAdmin):
    list_display = ("order", "customer", "status", "last_activity_at")
    list_filter = ("status",)
    search_fields = ("order__reference", "customer__username")
    readonly_fields = ("created_at", "last_activity_at")


@admin.register(Message)
class MessageAdmin(admin.ModelAdmin):
    list_display = ("conversation", "role", "created_at")
    list_filter = ("role",)
    search_fields = ("content",)
    readonly_fields = ("created_at",)


@admin.register(AgentRun)
class AgentRunAdmin(admin.ModelAdmin):
    list_display = ("conversation", "kind", "status", "provider", "model", "started_at")
    list_filter = ("kind", "status", "provider")
    readonly_fields = ("input_tokens", "output_tokens", "finished_at")


@admin.register(AgentEvent)
class AgentEventAdmin(admin.ModelAdmin):
    list_display = ("conversation", "type", "run", "created_at")
    list_filter = ("type",)
    readonly_fields = ("payload", "created_at")
