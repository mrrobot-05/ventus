"""Application service that turns customer chat messages into agent runs.

The views and the background worker both call into this module so that a chat
turn has exactly one implementation: store the customer's message, run the
support agent, persist its answer, and escalate a pending refund to the manager.
"""

from __future__ import annotations

import logging
import threading

from django.db import connection
from django.utils import timezone

from apps.agents.config import get_provider
from apps.agents.loop import AgentBusyError, AgentResult, run_agent
from apps.agents.prompts import task_prompt
from apps.agents.types import ProviderNotConfigured
from apps.catalog.models import RefundRequest
from apps.conversations.models import AgentEvent, AgentRun, Message
from apps.conversations.models import Conversation as StoredConversation

logger = logging.getLogger(__name__)

MAX_MESSAGE_LENGTH = 2000


def handle_customer_message(conversation, text) -> Message:
    """Validate, store and timestamp a customer message."""
    content = str(text or "").strip()
    if not 1 <= len(content) <= MAX_MESSAGE_LENGTH:
        raise ValueError(
            f"Message must be between 1 and {MAX_MESSAGE_LENGTH} characters after trimming."
        )

    message = Message.objects.create(
        conversation=conversation,
        role=Message.Role.CUSTOMER,
        content=content,
    )
    conversation.last_activity_at = timezone.now()
    conversation.save(update_fields=["last_activity_at"])
    return message


def pending_refund_for(conversation):
    """Return the newest pending refund for the conversation's order, if any."""
    return (
        conversation.order.refund_requests.filter(status=RefundRequest.Status.PENDING)
        .order_by("-requested_at", "-id")
        .first()
    )


def _save_agent_answer(conversation, result: AgentResult) -> None:
    """Persist a successful support answer as a message and a trace event."""
    message = Message.objects.create(
        conversation=conversation,
        role=Message.Role.AGENT,
        content=result.text,
    )
    AgentEvent.objects.create(
        conversation=conversation,
        run=result.run,
        type=AgentEvent.Type.MESSAGE,
        payload={"role": message.role, "content": message.content, "message_id": message.pk},
    )
    conversation.last_activity_at = timezone.now()
    conversation.save(update_fields=["last_activity_at"])


def emit_turn_complete(conversation) -> AgentEvent:
    """Publish the single terminal marker that ends the browser event stream."""
    return AgentEvent.objects.create(
        conversation=conversation,
        run=None,
        type=AgentEvent.Type.NOTE,
        payload={"kind": "turn_complete"},
    )


def run_support_turn(conversation, *, provider=None) -> AgentResult:
    """Run the support agent, save its reply and review any pending refund."""
    owns_provider = provider is None
    try:
        if owns_provider:
            provider = get_provider()
        result = run_agent(AgentRun.Kind.SUPPORT, conversation, provider=provider)
        if result.run.status == AgentRun.Status.SUCCEEDED:
            if result.text:
                _save_agent_answer(conversation, result)
            maybe_review_refund(conversation, provider=provider)
        return result
    finally:
        if owns_provider and provider is not None:
            provider.close()


def maybe_review_refund(conversation, *, provider=None) -> AgentResult | None:
    """Escalate the newest pending refund to the manager, if one needs review."""
    refund = pending_refund_for(conversation)
    if refund is None:
        return None
    if conversation.runs.filter(
        kind=AgentRun.Kind.MANAGER,
        status=AgentRun.Status.RUNNING,
    ).exists():
        logger.info("Skipping manager review: a manager run is already active.")
        return None
    try:
        return run_agent(
            AgentRun.Kind.MANAGER,
            conversation,
            refund=refund,
            prompt=task_prompt("manager", refund),
            provider=provider,
        )
    except AgentBusyError:
        logger.info("Manager review lost the race to another manager run.")
        return None


def _record_failure(conversation, exc: Exception, *, detail: str | None = None) -> None:
    """Log a background failure and publish it on the live event stream."""
    logger.warning("Support turn failed: %s: %s", type(exc).__name__, exc)
    if conversation is not None:
        AgentEvent.objects.create(
            conversation=conversation,
            run=None,
            type=AgentEvent.Type.RUN_FAILED,
            payload={"error": detail or f"Unexpected support turn error: {type(exc).__name__}"},
        )


def run_support_turn_safe(conversation_id) -> None:
    """Run a support turn, recording any failure as a streamable event."""
    conversation = None
    try:
        conversation = StoredConversation.objects.select_related("order").get(pk=conversation_id)
        run_support_turn(conversation)
    except (ProviderNotConfigured, AgentBusyError) as exc:
        _record_failure(conversation, exc, detail=str(exc))
    except Exception as exc:  # A background failure must never escape the thread.
        logger.exception("Unexpected support turn failure for conversation %s", conversation_id)
        _record_failure(conversation, exc)
    finally:
        # The terminal marker is the last event on every path, after any
        # RUN_FAILED, so the browser stream always closes cleanly.
        if conversation is not None:
            emit_turn_complete(conversation)
        # A background thread owns its connection; an enclosing transaction
        # (for example a TestCase) must keep its connection open.
        if not connection.in_atomic_block:
            connection.close()


def start_support_turn_async(conversation_id) -> threading.Thread:
    """Start a daemon thread that handles one support turn."""
    thread = threading.Thread(
        target=run_support_turn_safe,
        args=(conversation_id,),
        name=f"support-turn-{conversation_id}",
        daemon=True,
    )
    thread.start()
    return thread
