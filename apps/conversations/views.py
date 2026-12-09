"""Chat page, message API and server-sent event stream for conversations."""

from __future__ import annotations

import json
import time

from django.contrib.auth.decorators import login_required
from django.db import connection
from django.http import Http404, JsonResponse, StreamingHttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.http import require_POST

from apps.agents.config import provider_status
from apps.agents.service import handle_customer_message, start_support_turn_async
from apps.catalog.models import Order
from apps.conversations.models import AgentEvent, AgentRun, Conversation

STREAM_GRACE_SECONDS = 1.5
STREAM_MAX_SECONDS = 300
STREAM_POLL_SECONDS = 0.4
STREAM_HEARTBEAT_SECONDS = 10
STREAM_BATCH_SIZE = 100


def _get_conversation(request, reference):
    """Load or lazily create the conversation for an order, enforcing access."""
    order = get_object_or_404(
        Order.objects.select_related("product", "customer"), reference=reference
    )
    if not (request.user.is_staff or order.customer_id == request.user.pk):
        raise Http404("No conversation matches this reference.")
    # A staff member opening chat for the first time still creates the
    # conversation on behalf of the order's customer.
    conversation, _ = Conversation.objects.get_or_create(
        order=order, defaults={"customer": order.customer}
    )
    return conversation


@login_required
def conversation_detail(request, reference):
    """Render the customer chat page and its live agent timeline."""
    conversation = _get_conversation(request, reference)
    providers = provider_status()
    return render(
        request,
        "conversations/conversation.html",
        {
            "conversation": conversation,
            "messages": conversation.messages.order_by("id"),
            "runs": conversation.runs.order_by("-started_at", "-id"),
            "providers": providers,
            "provider_configured": any(provider["configured"] for provider in providers),
        },
    )


@login_required
@require_POST
def post_message(request, reference):
    """Store a customer message and kick off an asynchronous support turn."""
    conversation = _get_conversation(request, reference)

    is_json = "json" in request.headers.get("Content-Type", "").lower()
    if is_json:
        try:
            payload = json.loads(request.body or b"{}")
        except (UnicodeDecodeError, ValueError):
            return JsonResponse({"ok": False, "error": "Invalid JSON body."}, status=400)
        if not isinstance(payload, dict):
            return JsonResponse({"ok": False, "error": "Expected a JSON object."}, status=400)
        text = payload.get("message")
    else:
        text = request.POST.get("message")

    try:
        message = handle_customer_message(conversation, text)
    except ValueError as exc:
        return JsonResponse({"ok": False, "error": str(exc)}, status=400)

    start_support_turn_async(conversation.pk)

    if is_json:
        return JsonResponse(
            {
                "ok": True,
                "message_id": message.pk,
                "content": message.content,
                "role": message.role,
            },
            status=202,
        )
    return redirect("conversation", reference=conversation.order.reference)


@login_required
def event_stream(request, reference):
    """Stream new trace events for one conversation as SSE frames.

    Audience rule: staff following a conversation see the full trace, but a
    customer only ever sees events from their own support run plus the
    run-less stream signals that belong to the turn as a whole (the
    ``turn_complete`` note and a top-level run failure, both recorded with
    ``run=None``). Manager and risk runs are staff-internal -- their steps,
    tool results (including risk verdicts handed back as tool results) and
    recorded decisions must never reach this customer-facing stream; the
    order page and the staff console stay the surfaces where a decision is
    read. Decisions are withheld even when run-less, because the console's
    staff override records one that way, staff username included.
    """
    conversation = _get_conversation(request, reference)
    raw_cursor = request.headers.get("Last-Event-ID") or request.GET.get("after", "0")
    try:
        cursor = max(0, int(raw_cursor))
    except (TypeError, ValueError):
        cursor = 0
    start_cursor = cursor
    is_staff = request.user.is_staff

    def customer_can_see(event) -> bool:
        """Whether ``event`` may be shown to the customer owner."""
        if event.type == AgentEvent.Type.DECISION:
            return False
        if event.run_id is None:
            return True
        return event.run.kind == AgentRun.Kind.SUPPORT

    def events():
        nonlocal cursor
        started_at = time.monotonic()
        last_event_at = started_at
        last_heartbeat = started_at
        ended = False
        try:
            while time.monotonic() - started_at < STREAM_MAX_SECONDS:
                batch = list(
                    AgentEvent.objects.filter(conversation=conversation, id__gt=cursor)
                    .select_related("run")
                    .order_by("id")[:STREAM_BATCH_SIZE]
                )
                for event in batch:
                    # Advance the cursor past every event, including ones
                    # withheld below, so this connection never re-polls the
                    # same withheld batch. On a reconnect the client resumes
                    # from the last visible id it received, so withheld rows
                    # after it are re-scanned once -- and the run-less
                    # turn_complete marker that always ends a turn is itself
                    # visible, carrying the client's cursor past them.
                    cursor = event.id
                    last_event_at = time.monotonic()
                    if not is_staff and not customer_can_see(event):
                        continue
                    yield (
                        f"id: {event.id}\n"
                        f"event: {event.type}\n"
                        f"data: {json.dumps(event.payload)}\n\n"
                    )

                now = time.monotonic()
                if now - last_heartbeat >= STREAM_HEARTBEAT_SECONDS:
                    yield ": ping\n\n"
                    last_heartbeat = now

                finished = AgentEvent.objects.filter(
                    conversation=conversation,
                    id__gt=start_cursor,
                    type__in=(AgentEvent.Type.RUN_FINISHED, AgentEvent.Type.RUN_FAILED),
                ).exists()
                turn_complete = AgentEvent.objects.filter(
                    conversation=conversation,
                    id__gt=start_cursor,
                    type=AgentEvent.Type.NOTE,
                    payload__kind="turn_complete",
                ).exists()
                running = AgentRun.objects.filter(
                    conversation=conversation,
                    status=AgentRun.Status.RUNNING,
                ).exists()
                settled = turn_complete or (
                    finished and time.monotonic() - last_event_at >= STREAM_GRACE_SECONDS
                )
                if settled and not running:
                    # A support run may be followed by a manager run, and a
                    # nested risk failure is not terminal, so require every
                    # run to have settled before ending the browser stream.
                    yield "event: stream_end\ndata: {}\n\n"
                    ended = True
                    break
                if len(batch) < STREAM_BATCH_SIZE:
                    time.sleep(STREAM_POLL_SECONDS)
            if not ended:
                running = AgentRun.objects.filter(
                    conversation=conversation,
                    status=AgentRun.Status.RUNNING,
                ).exists()
                yield (
                    "event: stream_end\n"
                    f"data: {json.dumps({'reason': 'timeout', 'running': running})}\n\n"
                )
        finally:
            # The stream owns its connection; never close one held by a
            # surrounding transaction (for example inside a TestCase).
            if not connection.in_atomic_block:
                connection.close()

    response = StreamingHttpResponse(events(), content_type="text/event-stream")
    response["Cache-Control"] = "no-cache"
    response["X-Accel-Buffering"] = "no"
    return response
