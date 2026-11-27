"""The bounded, observable agent loop shared by support, manager and risk runs."""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass
from datetime import timedelta
from enum import Enum

from django.conf import settings
from django.db import IntegrityError, transaction
from django.utils import timezone

from apps.agents.config import get_provider
from apps.agents.prompts import system_prompt, task_prompt
from apps.agents.tools import AgentContext, execute_tool, tool_specs, tools_for
from apps.agents.types import LLMError, Message, Role
from apps.conversations.models import AgentEvent, AgentRun
from apps.conversations.models import Message as StoredMessage


@dataclass(frozen=True)
class AgentResult:
    """The persisted run and the final answer text (empty on failure)."""

    run: AgentRun
    text: str


class AgentBusyError(Exception):
    """Raised when another run of the same kind is already active."""


TOOL_RESULT_MAX_CHARS = 2000

logger = logging.getLogger(__name__)


def _emit(conversation, run: AgentRun, event_type: str, payload: dict) -> None:
    """Append one trace event for the dashboard."""
    AgentEvent.objects.create(
        conversation=conversation,
        run=run,
        type=event_type,
        payload=payload,
    )


def _initial_messages(kind: str, conversation, prompt: str | None, refund) -> list[Message]:
    """Build the first provider messages for a run."""
    messages = [Message(role=Role.SYSTEM, content=system_prompt(kind))]
    if kind == AgentRun.Kind.SUPPORT:
        recent = list(conversation.messages.order_by("-id")[:20])
        turns: list[Message] = []
        for stored in reversed(recent):
            role = Role.USER if stored.role == StoredMessage.Role.CUSTOMER else Role.ASSISTANT
            if turns and turns[-1].role == role:
                previous = turns[-1]
                turns[-1] = Message(role=role, content=f"{previous.content}\n\n{stored.content}")
            else:
                turns.append(Message(role=role, content=stored.content))
        messages.extend(turns)
    else:
        messages.append(
            Message(
                role=Role.USER,
                content=prompt if prompt is not None else task_prompt(kind, refund),
            )
        )
    return messages


def reap_stale_runs(conversation) -> None:
    """Fail runs left RUNNING by a stopped worker before starting a new one.

    A run older than the configured wall-clock budget plus every retry attempt
    and a small grace period can no longer be trusted; settling it releases its
    per-kind uniqueness slot. A step may start just before the deadline, so a
    legitimate run can still be working when the budget itself expires.
    """
    cutoff = timezone.now() - timedelta(
        seconds=settings.LLM_MAX_RUN_SECONDS
        + (settings.LLM_MAX_RETRIES + 1) * settings.LLM_TIMEOUT_SECONDS
        + 30
    )
    stale = list(
        AgentRun.objects.filter(
            conversation=conversation,
            status=AgentRun.Status.RUNNING,
            started_at__lt=cutoff,
        )
    )
    if not stale:
        return
    finished_at = timezone.now()
    for run in stale:
        run.status = AgentRun.Status.FAILED
        run.error = "Run timed out or the worker stopped."
        run.finished_at = finished_at
        run.save(update_fields=["status", "error", "finished_at"])
        _emit(conversation, run, AgentEvent.Type.RUN_FAILED, {"error": run.error})


def run_agent(
    kind,
    conversation,
    *,
    prompt: str | None = None,
    refund=None,
    provider=None,
    max_steps: int | None = None,
    max_seconds: float | None = None,
) -> AgentResult:
    """Run one bounded agent loop and persist its trace.

    A provider error marks the run failed and returns an empty answer; no run
    is ever left in the RUNNING state.
    """
    kind_value = kind.value if isinstance(kind, Enum) else str(kind)
    kind_value = str(kind_value).strip().lower()
    if kind_value not in AgentRun.Kind.values:
        raise ValueError(f"Unknown agent kind: {kind!r}.")

    reap_stale_runs(conversation)

    # Resolve before creating the run: a missing provider must leave no trace.
    owns_provider = provider is None
    if owns_provider:
        provider = get_provider()

    try:
        # A savepoint keeps an IntegrityError from breaking an outer transaction.
        with transaction.atomic():
            run = AgentRun.objects.create(
                conversation=conversation,
                kind=kind_value,
                status=AgentRun.Status.RUNNING,
                provider=provider.name,
                model=provider.model,
            )
    except IntegrityError as exc:
        if owns_provider:
            provider.close()
        raise AgentBusyError(
            f"A {kind_value} run is already active for this conversation."
        ) from exc

    ctx = AgentContext(
        conversation=conversation,
        run=run,
        order=conversation.order,
        refund=refund,
        provider=provider,
    )
    tools = tools_for(kind_value)
    specs = tool_specs(tools)
    steps = settings.LLM_MAX_STEPS if max_steps is None else max_steps
    seconds = settings.LLM_MAX_RUN_SECONDS if max_seconds is None else max_seconds
    deadline = time.monotonic() + seconds

    input_tokens = 0
    output_tokens = 0
    final_text = ""
    failure = ""
    success = False

    try:
        try:
            _emit(
                conversation,
                run,
                AgentEvent.Type.RUN_STARTED,
                {"kind": kind_value, "provider": provider.name, "model": provider.model},
            )
            messages = _initial_messages(kind_value, conversation, prompt, refund)

            for step in range(1, steps + 1):
                if time.monotonic() > deadline:
                    failure = "Agent run exceeded its time budget."
                    break

                try:
                    response = provider.complete(messages, specs)
                except LLMError as exc:
                    failure = str(exc) or type(exc).__name__
                    break

                input_tokens += response.usage.input_tokens
                output_tokens += response.usage.output_tokens
                _emit(
                    conversation,
                    run,
                    AgentEvent.Type.STEP,
                    {
                        "step": step,
                        "text": response.text,
                        "tool_calls": [
                            {"name": call.name, "arguments": call.arguments}
                            for call in response.tool_calls
                        ],
                        "input_tokens": input_tokens,
                        "output_tokens": output_tokens,
                    },
                )

                if not response.has_tool_calls:
                    if not response.text.strip():
                        failure = "Model returned no text."
                        break
                    final_text = response.text
                    success = True
                    break

                for call in response.tool_calls:
                    _emit(
                        conversation,
                        run,
                        AgentEvent.Type.TOOL_CALL,
                        {"name": call.name, "arguments": call.arguments},
                    )

                outcomes = []
                for call in response.tool_calls:
                    outcome = execute_tool(tools, call.name, call.arguments, ctx)
                    outcomes.append((call, outcome))
                    _emit(
                        conversation,
                        run,
                        AgentEvent.Type.TOOL_RESULT,
                        {
                            "name": call.name,
                            "ok": outcome.ok,
                            "content": outcome.content[:TOOL_RESULT_MAX_CHARS],
                        },
                    )

                messages.append(
                    Message(
                        role=Role.ASSISTANT,
                        content=response.text,
                        tool_calls=tuple(response.tool_calls),
                    )
                )
                for call, outcome in outcomes:
                    messages.append(
                        Message(
                            role=Role.TOOL,
                            content=outcome.content,
                            tool_call_id=call.id,
                        )
                    )

            if not success and not failure:
                failure = f"Agent run exceeded its step budget ({steps} steps)."
        except Exception as exc:
            logger.exception("Unexpected %s agent error", kind_value)
            failure = f"Unexpected agent error: {type(exc).__name__}"
        if not success and not failure:
            failure = "Agent run did not produce a final answer."
        status = AgentRun.Status.SUCCEEDED if success else AgentRun.Status.FAILED
        error = "" if success else failure
        finished_at = timezone.now()
        if not success:
            final_text = ""

        # A slow provider call can overlap the reaper: if another worker has
        # already settled this run, do not overwrite it, emit a terminal event
        # or return an answer that the service might persist.
        updated = AgentRun.objects.filter(pk=run.pk, status=AgentRun.Status.RUNNING).update(
            status=status,
            error=error,
            finished_at=finished_at,
            input_tokens=input_tokens,
            output_tokens=output_tokens,
        )
        if not updated:
            run.refresh_from_db()
            return AgentResult(run, "")

        run.status = status
        run.error = error
        run.finished_at = finished_at
        run.input_tokens = input_tokens
        run.output_tokens = output_tokens

        if success:
            _emit(
                conversation,
                run,
                AgentEvent.Type.RUN_FINISHED,
                {
                    "duration_ms": run.duration_ms,
                    "input_tokens": input_tokens,
                    "output_tokens": output_tokens,
                },
            )
        else:
            _emit(
                conversation,
                run,
                AgentEvent.Type.RUN_FAILED,
                {"error": error},
            )
    finally:
        if owns_provider:
            provider.close()

    return AgentResult(run, final_text)
