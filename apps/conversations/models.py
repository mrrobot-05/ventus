"""Conversation, message and AI trace models."""

from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import models
from django.utils import timezone

from apps.catalog.models import Order


class Conversation(models.Model):
    class Status(models.TextChoices):
        OPEN = "open", "Open"
        RESOLVED = "resolved", "Resolved"

    order = models.OneToOneField(Order, on_delete=models.CASCADE, related_name="conversation")
    customer = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="conversations"
    )
    status = models.CharField(max_length=20, choices=Status.choices, default=Status.OPEN)
    created_at = models.DateTimeField(auto_now_add=True)
    last_activity_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["-last_activity_at"]
        indexes = [
            models.Index(fields=["status", "-last_activity_at"], name="conv_status_activity_idx"),
        ]

    def __str__(self) -> str:
        return f"Conversation for {self.order.reference} ({self.status})"

    def clean(self):
        if self.customer_id and self.order_id and self.customer_id != self.order.customer_id:
            raise ValidationError("Conversation customer must match the order customer.")


class Message(models.Model):
    class Role(models.TextChoices):
        CUSTOMER = "customer", "Customer"
        AGENT = "agent", "Agent"

    conversation = models.ForeignKey(
        Conversation, on_delete=models.CASCADE, related_name="messages"
    )
    role = models.CharField(max_length=20, choices=Role.choices)
    content = models.TextField()
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["created_at", "id"]
        indexes = [
            models.Index(fields=["conversation", "created_at"], name="msg_conv_created_idx"),
        ]

    def __str__(self) -> str:
        return f"{self.get_role_display()} message on {self.conversation.order.reference}"


class AgentRun(models.Model):
    class Kind(models.TextChoices):
        SUPPORT = "support", "Support"
        MANAGER = "manager", "Manager"
        RISK = "risk", "Risk"

    class Status(models.TextChoices):
        RUNNING = "running", "Running"
        SUCCEEDED = "succeeded", "Succeeded"
        FAILED = "failed", "Failed"

    conversation = models.ForeignKey(Conversation, on_delete=models.CASCADE, related_name="runs")
    kind = models.CharField(max_length=20, choices=Kind.choices)
    status = models.CharField(max_length=20, choices=Status.choices, default=Status.RUNNING)
    provider = models.CharField(max_length=40, blank=True)
    model = models.CharField(max_length=80, blank=True)
    started_at = models.DateTimeField(default=timezone.now)
    finished_at = models.DateTimeField(null=True, blank=True)
    input_tokens = models.PositiveIntegerField(default=0)
    output_tokens = models.PositiveIntegerField(default=0)
    error = models.TextField(blank=True)

    class Meta:
        ordering = ["-started_at"]
        constraints = [
            models.UniqueConstraint(
                fields=["conversation", "kind"],
                condition=models.Q(status="running"),
                name="one_running_run_per_kind",
            ),
        ]
        indexes = [
            models.Index(fields=["conversation", "-started_at"], name="run_conv_started_idx"),
        ]

    def __str__(self) -> str:
        return f"{self.get_kind_display()} run #{self.pk} ({self.status})"

    @property
    def duration_ms(self) -> int | None:
        """Elapsed milliseconds, or None while the run is still in progress."""
        if self.finished_at is None:
            return None
        return int((self.finished_at - self.started_at).total_seconds() * 1000)


class AgentEvent(models.Model):
    class Type(models.TextChoices):
        RUN_STARTED = "run_started", "Run started"
        STEP = "step", "Step"
        TOOL_CALL = "tool_call", "Tool call"
        TOOL_RESULT = "tool_result", "Tool result"
        MESSAGE = "message", "Message"
        DECISION = "decision", "Decision"
        RUN_FINISHED = "run_finished", "Run finished"
        RUN_FAILED = "run_failed", "Run failed"
        NOTE = "note", "Note"

    conversation = models.ForeignKey(Conversation, on_delete=models.CASCADE, related_name="events")
    run = models.ForeignKey(
        AgentRun, on_delete=models.SET_NULL, null=True, blank=True, related_name="events"
    )
    type = models.CharField(max_length=24, choices=Type.choices)
    payload = models.JSONField(default=dict)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["id"]
        indexes = [
            models.Index(fields=["conversation", "id"], name="evt_conv_id_idx"),
        ]

    def __str__(self) -> str:
        return f"{self.get_type_display()} event on {self.conversation.order.reference}"
