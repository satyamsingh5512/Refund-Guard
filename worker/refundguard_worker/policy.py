"""Deterministic policy rules. The LLM proposes; this code decides what happens next.

Result per proposal: auto_approve, needs_human, block (refund proposals) or no_action (no money involved).
The payments service repeats the block rules as hard limits, so a bug here still cannot over-refund.
Only data-confirmed small duplicate charges are auto-approved; every other refund needs a human.
"""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import yaml

_DEFAULT_FILE = Path(__file__).resolve().parents[2] / "config" / "policy.yml"
REFUND_ACTIONS = ("full_refund", "partial_refund")


@dataclass(frozen=True)
class PolicyConfig:
    refund_window_days: int = 30
    duplicate_window_days: int = 180
    auto_approve_limit_paise: int = 200_000
    max_refunds_30d: int = 3
    min_confidence: float = 0.7
    duplicate_gap_seconds: int = 600

    @classmethod
    def load(cls, path: str | Path | None = None) -> PolicyConfig:
        p = Path(path or os.environ.get("POLICY_CONFIG", _DEFAULT_FILE))
        data = yaml.safe_load(p.read_text()) if p.exists() else {}
        return cls(**{k: v for k, v in (data or {}).items() if k in cls.__dataclass_fields__})


@dataclass
class Facts:
    """What the rules look at, fetched from the payments service (never from the agent)."""

    ticket_customer_id: str
    payment: dict[str, Any] | None
    customer_payments: list[dict[str, Any]]
    customer_refunds: list[dict[str, Any]]
    customer_risk_flag: bool
    now: datetime


@dataclass
class Verdict:
    result: str
    hits: list[dict[str, str]] = field(default_factory=list)
    duplicate_confirmed: bool = False


def _ts(value: Any) -> datetime | None:
    if not isinstance(value, str):
        return None
    return datetime.fromisoformat(value.replace("Z", "+00:00"))


def duplicate_confirmed(payment: dict[str, Any], others: list[dict[str, Any]], gap_seconds: int) -> bool:
    """Another captured payment from the same customer, same merchant, same amount, within the gap."""
    t = _ts(payment.get("captured_at"))
    if t is None or payment.get("status") != "captured":
        return False
    for o in others:
        if o["id"] == payment["id"] or o.get("status") != "captured":
            continue
        ot = _ts(o.get("captured_at"))
        if (ot is not None and o["merchant_id"] == payment["merchant_id"]
                and o["amount_paise"] == payment["amount_paise"] and abs((t - ot).total_seconds()) <= gap_seconds):
            return True
    return False


def evaluate(proposal: dict[str, Any], facts: Facts, cfg: PolicyConfig) -> Verdict:
    action = proposal.get("action")
    if action not in REFUND_ACTIONS:
        return Verdict("no_action")

    hits: list[dict[str, str]] = []

    def hit(rule: str, result: str, detail: str) -> None:
        hits.append({"rule": rule, "result": result, "detail": detail})

    amount = int(proposal.get("amount_paise") or 0)
    p = facts.payment
    if p is None:
        hit("payment_exists", "block", "the proposed payment was not found")
        return Verdict("block", hits)
    if p.get("customer_id") != facts.ticket_customer_id:
        hit("payment_belongs_to_customer", "block", "payment does not belong to the ticket's customer")
    if p.get("status") != "captured":
        hit("payment_captured", "block", f"payment status is {p.get('status')}")
    if amount <= 0:
        hit("positive_amount", "block", "amount must be positive")
    refundable = int(p.get("refundable_paise", 0))
    if amount > refundable:
        hit("within_refundable", "block", f"amount {amount} exceeds refundable {refundable}")
    if any(h["result"] == "block" for h in hits):
        return Verdict("block", hits)

    category = proposal.get("category")
    is_dup = duplicate_confirmed(p, facts.customer_payments, cfg.duplicate_gap_seconds)
    window = cfg.duplicate_window_days if (category == "duplicate_charge" and is_dup) else cfg.refund_window_days
    captured = _ts(p.get("captured_at"))
    if captured is not None and facts.now - captured > timedelta(days=window):
        hit("refund_window", "needs_human", f"payment is older than {window} days")
    if amount > cfg.auto_approve_limit_paise:
        hit("auto_approve_limit", "needs_human", f"amount {amount} is above {cfg.auto_approve_limit_paise}")
    since = facts.now - timedelta(days=30)
    recent = [r for r in facts.customer_refunds
              if r.get("status") != "failed" and (_ts(r.get("created_at")) or since) > since]
    if len(recent) > cfg.max_refunds_30d:
        hit("refund_frequency", "needs_human", f"{len(recent)} refunds in the last 30 days")
    if category == "fraud_claim":
        hit("fraud_claim", "needs_human", "fraud claims always go to a human")
    if float(proposal.get("confidence") or 0) < cfg.min_confidence:
        hit("agent_confidence", "needs_human", f"confidence below {cfg.min_confidence}")
    if facts.customer_risk_flag:
        hit("customer_risk_flag", "needs_human", "customer is flagged for review")
    if action == "full_refund" and amount != refundable:
        hit("full_refund_amount", "needs_human", "full refund amount differs from the refundable amount")

    if any(h["result"] == "needs_human" for h in hits):
        return Verdict("needs_human", hits, is_dup)
    if category == "duplicate_charge" and is_dup:
        hit("confirmed_duplicate", "auto_approve", "duplicate charge confirmed by payment records")
        return Verdict("auto_approve", hits, True)
    hit("not_auto_approvable", "needs_human", "only data-confirmed duplicate charges are auto-approved")
    return Verdict("needs_human", hits, is_dup)
