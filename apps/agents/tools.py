"""Scoped tools exposed to each agent, plus argument validation and dispatch."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from decimal import Decimal
from enum import Enum

from django.db.models import Sum

from apps.agents.types import ToolSpec
from apps.catalog.models import RefundRequest
from apps.catalog.services import record_refund_decision, refund_eligibility, request_refund
from apps.conversations.models import AgentEvent, AgentRun, Conversation
from apps.knowledge.services import format_hits, search


@dataclass
class AgentContext:
    """Everything a tool handler may read or update during one agent run."""

    conversation: Conversation
    run: AgentRun
    order: object
    refund: RefundRequest | None = None
    provider: object | None = None
    decision_recorded: bool = False
    risk_assessment: str = ""


class ToolError(Exception):
    """Base class for errors raised while selecting, validating or running a tool."""


class ToolValidationError(ToolError):
    """The model supplied arguments that do not match the tool schema."""


class ToolExecutionError(ToolError):
    """A tool handler could not complete its work."""


@dataclass(frozen=True)
class ToolOutcome:
    """Result of one tool call, safe to feed back to the model."""

    ok: bool
    content: str


@dataclass
class Tool:
    """One callable tool together with the JSON Schema sent to the provider."""

    name: str
    description: str
    parameters: dict
    handler: Callable[[AgentContext, dict], str]


ToolHandler = Callable[[AgentContext, dict], str]

_JSON_TYPES: dict[str, tuple[type, ...]] = {
    "string": (str,),
    "integer": (int,),
    "number": (int, float),
    "boolean": (bool,),
    "object": (dict,),
    "array": (list,),
}


def validate_arguments(tool: Tool, arguments) -> None:
    """Validate a tool call against its schema, raising ``ToolValidationError``.

    Errors always name both the tool and the offending field so the model can
    correct its next attempt without guessing.
    """

    def reject(field: str, problem: str) -> ToolValidationError:
        return ToolValidationError(f"Tool {tool.name}: field '{field}' {problem}.")

    if not isinstance(arguments, dict):
        raise ToolValidationError(f"Tool {tool.name}: arguments must be an object.")

    schema = tool.parameters or {}
    properties = schema.get("properties", {}) or {}
    required = schema.get("required", []) or []

    for field in arguments:
        if field not in properties:
            raise reject(field, "is not allowed")
    for field in required:
        if field not in arguments:
            raise reject(field, "is required")

    for field, value in arguments.items():
        spec = properties.get(field, {}) or {}
        expected = spec.get("type")
        if expected in _JSON_TYPES:
            valid = _JSON_TYPES[expected]
            if isinstance(value, bool) and expected not in {"boolean"}:
                raise reject(field, f"must be a {expected}")
            if not isinstance(value, valid):
                raise reject(field, f"must be a {expected}")

        if "enum" in spec and value not in spec["enum"]:
            choices = ", ".join(str(choice) for choice in spec["enum"])
            raise reject(field, f"must be one of: {choices}")

        if isinstance(value, str):
            if "minLength" in spec and len(value) < spec["minLength"]:
                raise reject(field, f"must be at least {spec['minLength']} characters")
            if "maxLength" in spec and len(value) > spec["maxLength"]:
                raise reject(field, f"must be at most {spec['maxLength']} characters")

        if isinstance(value, (int, float)) and not isinstance(value, bool):
            if "minimum" in spec and value < spec["minimum"]:
                raise reject(field, f"must be at least {spec['minimum']}")
            if "maximum" in spec and value > spec["maximum"]:
                raise reject(field, f"must be at most {spec['maximum']}")


def execute_tool(
    tools: Sequence[Tool],
    name: str,
    arguments,
    ctx: AgentContext,
) -> ToolOutcome:
    """Run one named tool, converting every failure into an error outcome."""
    try:
        tool = next((candidate for candidate in tools if candidate.name == name), None)
        if tool is None:
            raise ToolValidationError(f"Unknown tool {name!r}.")
        validate_arguments(tool, arguments)
        content = tool.handler(ctx, arguments)
    except ToolError as exc:
        return ToolOutcome(False, f"Tool error: {exc}")
    except Exception as exc:  # A broken tool must never abort the agent loop.
        return ToolOutcome(False, f"Tool error: {type(exc).__name__}: {exc}")
    return ToolOutcome(True, str(content))


def _schema(properties: dict | None = None, required: Sequence[str] = ()) -> dict:
    """Build a strict object schema for a tool."""
    return {
        "type": "object",
        "properties": properties or {},
        "required": list(required),
        "additionalProperties": False,
    }


def _format(value) -> str:
    """Render dates and optional values as stable tool text."""
    if value is None:
        return "unknown"
    return str(value)


def _require_order(ctx: AgentContext):
    if ctx.order is None:
        raise ToolExecutionError("No order is attached to this agent run.")
    return ctx.order


def _require_refund(ctx: AgentContext) -> RefundRequest:
    if ctx.refund is None:
        raise ToolExecutionError("No refund request is attached to this agent run.")
    return ctx.refund


def _require_customer(ctx: AgentContext):
    if ctx.order is not None:
        return ctx.order.customer
    refund = _require_refund(ctx)
    return refund.order.customer


def _refund_counts(customer) -> str:
    """Summarize a customer's refund requests by status."""
    requests = RefundRequest.objects.filter(order__customer=customer)
    parts = [
        f"{requests.filter(status=status).count()} {status}"
        for status in RefundRequest.Status.values
    ]
    return f"{', '.join(parts)} ({requests.count()} total)"


def _get_order_details(ctx: AgentContext, args: dict) -> str:
    order = _require_order(ctx)
    eligibility = refund_eligibility(order)
    lines = [
        f"Order {order.reference}: {order.product.name} ({order.product.category}), "
        f"quantity {order.quantity}, total {order.total}, status {order.status}.",
        f"Placed: {_format(order.placed_at)}. Delivered: {_format(order.delivered_at)}.",
        f"Carrier: {order.carrier or 'unknown'}. Tracking: {order.tracking_number or 'unknown'}.",
    ]

    requests = list(order.refund_requests.all())
    if requests:
        lines.append("Refund requests:")
        for refund in requests:
            lines.append(
                f"- {refund.status} (source {refund.source}), requested "
                f"{_format(refund.requested_at)}, reason: {refund.reason}, "
                f"note: {refund.decision_note or 'none'}"
            )
    else:
        lines.append("Refund requests: none.")

    lines.append(
        f"Eligibility: {'eligible' if eligibility.eligible else 'not eligible'}. "
        f"Reasons: {'; '.join(eligibility.reasons) or 'none'}. "
        f"Window: {eligibility.window_days if eligibility.window_days is not None else 'n/a'} days. "
        f"Days since delivery: "
        f"{eligibility.days_since_delivery if eligibility.days_since_delivery is not None else 'unknown'}."
    )
    return "\n".join(lines)


def _search_knowledge(ctx: AgentContext, args: dict) -> str:
    return format_hits(search(args["query"], args.get("limit", 3)))


def _request_refund(ctx: AgentContext, args: dict) -> str:
    order = _require_order(ctx)
    try:
        refund = request_refund(order, args["reason"], source=RefundRequest.Source.AGENT)
    except ValueError as exc:
        raise ToolExecutionError(str(exc)) from exc
    ctx.refund = refund
    return (
        f"Refund request #{refund.pk} for order {order.reference} is pending. "
        "A manager will review it; approval is not guaranteed."
    )


def _get_refund_details(ctx: AgentContext, args: dict) -> str:
    refund = _require_refund(ctx)
    order = refund.order
    return "\n".join(
        [
            f"Refund #{refund.pk}: status {refund.status}, source {refund.source}.",
            f"Reason: {refund.reason}",
            f"Requested: {_format(refund.requested_at)}. "
            f"Decided: {_format(refund.decided_at)}. "
            f"Note: {refund.decision_note or 'none'}.",
            f"Order {order.reference}: {order.product.name} ({order.product.category}), "
            f"quantity {order.quantity}, total {order.total}, status {order.status}, "
            f"delivered {_format(order.delivered_at)}.",
            f"Customer refund history: {_refund_counts(order.customer)}.",
        ]
    )


def _get_customer_history(ctx: AgentContext, args: dict) -> str:
    customer = _require_customer(ctx)
    orders = customer.orders
    total_spend = orders.aggregate(total=Sum("total"))["total"] or Decimal("0")
    lines = [
        f"Customer {customer.username}: account created {_format(customer.date_joined)}.",
        f"Orders: {orders.count()}. Total spend: {total_spend:.2f}.",
        f"Refund requests: {_refund_counts(customer)}.",
        "Latest refunds:",
    ]
    latest = (
        RefundRequest.objects.filter(order__customer=customer)
        .select_related("order")
        .order_by("-requested_at")[:3]
    )
    for refund in latest:
        lines.append(
            f"- {refund.order.reference}: {refund.status}, "
            f"requested {_format(refund.requested_at)}, reason: {refund.reason}"
        )
    if not latest:
        lines.append("- none")
    return "\n".join(lines)


def _assess_risk(ctx: AgentContext, args: dict) -> str:
    # Imported lazily: loop.py imports this module to build the tool list.
    from apps.agents.loop import run_agent
    from apps.agents.prompts import task_prompt

    try:
        result = run_agent(
            AgentRun.Kind.RISK,
            ctx.conversation,
            refund=ctx.refund,
            prompt=task_prompt("risk", ctx.refund),
            provider=ctx.provider,
        )
    except Exception as exc:
        ctx.risk_assessment = f"Risk assessment failed: {type(exc).__name__}: {exc}"
        return ctx.risk_assessment

    if result.run.status != AgentRun.Status.SUCCEEDED:
        ctx.risk_assessment = f"Risk assessment failed: {result.run.error or 'unknown error'}"
    else:
        ctx.risk_assessment = result.text
    return ctx.risk_assessment


def _record_decision(ctx: AgentContext, args: dict) -> str:
    refund = _require_refund(ctx)
    try:
        decided = record_refund_decision(
            refund,
            decision=args["decision"],
            note=args["note"],
            decided_by=None,
        )
    except ValueError as exc:
        raise ToolExecutionError(str(exc)) from exc
    ctx.decision_recorded = True
    AgentEvent.objects.create(
        conversation=ctx.conversation,
        run=ctx.run,
        type=AgentEvent.Type.DECISION,
        payload={
            "refund_id": decided.pk,
            "decision": decided.status,
            "note": decided.decision_note,
            "source": "manager",
        },
    )
    return (
        f"Refund #{decided.pk} for order {decided.order.reference} is now "
        f"{decided.status}. Note: {decided.decision_note}"
    )


_SUPPORT_TOOLS = [
    Tool(
        name="get_order_details",
        description="Look up the current order, its refund requests and refund eligibility.",
        parameters=_schema(),
        handler=_get_order_details,
    ),
    Tool(
        name="search_knowledge",
        description="Search the authored policy and support documents for facts.",
        parameters=_schema(
            {
                "query": {
                    "type": "string",
                    "minLength": 2,
                    "maxLength": 200,
                    "description": "What to look for in the knowledge base.",
                },
                "limit": {
                    "type": "integer",
                    "minimum": 1,
                    "maximum": 5,
                    "default": 3,
                    "description": "Maximum number of excerpts to return.",
                },
            },
            ["query"],
        ),
        handler=_search_knowledge,
    ),
    Tool(
        name="request_refund",
        description="Create a pending refund request for a customer who supplied a reason.",
        parameters=_schema(
            {
                "reason": {
                    "type": "string",
                    "minLength": 10,
                    "maxLength": 1000,
                    "description": "The refund reason in the customer's own words.",
                },
            },
            ["reason"],
        ),
        handler=_request_refund,
    ),
]

_MANAGER_TOOLS = [
    Tool(
        name="get_refund_details",
        description="Read the pending refund, its order summary and the customer's refund counts.",
        parameters=_schema(),
        handler=_get_refund_details,
    ),
    Tool(
        name="assess_risk",
        description="Ask the risk agent for a low, medium or high abuse/fraud assessment.",
        parameters=_schema(),
        handler=_assess_risk,
    ),
    Tool(
        name="record_decision",
        description="Record exactly one approved or denied decision on the pending refund.",
        parameters=_schema(
            {
                "decision": {
                    "type": "string",
                    "enum": ["approved", "denied"],
                    "description": "The manager's decision.",
                },
                "note": {
                    "type": "string",
                    "minLength": 5,
                    "maxLength": 500,
                    "description": "Short reason for the decision.",
                },
            },
            ["decision", "note"],
        ),
        handler=_record_decision,
    ),
]

_RISK_TOOLS = [
    Tool(
        name="get_customer_history",
        description="Read the customer's account date, orders, spend and refund history.",
        parameters=_schema(),
        handler=_get_customer_history,
    ),
    Tool(
        name="get_refund_details",
        description="Read the refund under review and its order summary.",
        parameters=_schema(),
        handler=_get_refund_details,
    ),
]

_TOOLS_BY_KIND = {
    "support": _SUPPORT_TOOLS,
    "manager": _MANAGER_TOOLS,
    "risk": _RISK_TOOLS,
}


def tools_for(kind) -> list[Tool]:
    """Return a fresh list of the tools scoped to one agent kind."""
    value = kind.value if isinstance(kind, Enum) else str(kind)
    value = value.strip().lower()
    try:
        return list(_TOOLS_BY_KIND[value])
    except KeyError as exc:
        raise ValueError(f"Unknown agent kind: {kind!r}.") from exc


def tool_specs(tools: Sequence[Tool]) -> list[ToolSpec]:
    """Convert tools into the provider-neutral declarations sent to an LLM."""
    return [
        ToolSpec(name=tool.name, description=tool.description, parameters=tool.parameters)
        for tool in tools
    ]
