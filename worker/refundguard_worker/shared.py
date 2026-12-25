"""Workflow and activity inputs/outputs. Plain dataclasses so Temporal's JSON converter handles them."""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

TASK_QUEUE = "refund-queue"


@dataclass
class DecisionSignal:
    approved: bool
    approver: str


@dataclass
class AgentOutput:
    proposal_id: int
    ticket_id: str
    customer_id: str
    action: str
    payment_id: str | None
    amount_paise: int
    category: str
    confidence: float
    reused: bool = False


@dataclass
class PolicyOutput:
    result: str
    decision_id: int
    hits: list[dict[str, Any]] = field(default_factory=list)


@dataclass
class ExecuteRefundInput:
    ticket_id: str
    customer_id: str
    payment_id: str
    amount_paise: int
    reason: str
    approved_by: str
    idempotency_key: str


@dataclass
class RefundOutput:
    ok: bool
    refund_id: str | None = None
    error: str | None = None
    replayed: bool = False


@dataclass
class MarkTicketInput:
    ticket_id: str
    status: str
    details: dict[str, Any] = field(default_factory=dict)
    expire_decision_id: int | None = None
