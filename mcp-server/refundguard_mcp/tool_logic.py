"""Tool behaviour, independent of the MCP transport so it can be unit tested.

Every tool runs inside a ticket scope: the ticket id comes from the caller's X-Ticket-Id header (set by the
worker's code, never by the model) and resolves to exactly one customer. A tool can only see that customer's
data. Lookups outside the scope fail with the same message as a missing record, so the agent cannot even
learn whether another customer's payment exists.
"""
from __future__ import annotations

import re
import time
from dataclasses import dataclass
from typing import Any, Protocol

TICKET_ID = re.compile(r"^tkt_[A-Za-z0-9_]{1,60}$")
OBJECT_ID = re.compile(r"^[A-Za-z0-9_]{1,64}$")
ACTIONS = {"full_refund", "partial_refund", "no_refund", "escalate"}
CATEGORIES = {"duplicate_charge", "not_received", "quality", "fraud_claim", "other"}


class ToolInputError(Exception):
    """A message safe to show to the model."""


class PaymentsApi(Protocol):
    async def get_ticket(self, ticket_id: str) -> dict[str, Any] | None: ...

    async def get_payment(self, payment_id: str) -> dict[str, Any] | None: ...

    async def customer_payments(self, customer_id: str, days: int) -> dict[str, Any]: ...

    async def customer_refunds(self, customer_id: str) -> dict[str, Any]: ...

    async def store_proposal(self, body: dict[str, Any]) -> dict[str, Any]: ...


class PolicySearch(Protocol):
    async def search(self, query: str, k: int) -> list[dict[str, Any]]: ...


@dataclass(frozen=True)
class Scope:
    ticket_id: str
    customer_id: str


def _trim_refund(r: dict[str, Any]) -> dict[str, Any]:
    return {k: r.get(k) for k in ("id", "payment_id", "amount_paise", "reason", "status", "created_at")}


def trim_payment(p: dict[str, Any]) -> dict[str, Any]:
    """Only the fields the agent needs. No customer PII is ever returned by the tools."""
    return {
        "id": p["id"], "merchant_id": p["merchant_id"], "amount_paise": p["amount_paise"],
        "refunded_paise": p["refunded_paise"], "refundable_paise": p["refundable_paise"],
        "currency": p.get("currency"), "status": p["status"], "captured_at": p.get("captured_at"),
        "method": p.get("method"), "items": p.get("items") or [],
        "refunds": [_trim_refund(r) for r in p.get("refunds") or []],
    }


class ToolService:
    def __init__(self, payments: PaymentsApi, policy: PolicySearch, scope_ttl_s: float = 60):
        self.payments = payments
        self.policy = policy
        self._scope_cache: dict[str, tuple[float, Scope]] = {}
        self._ttl = scope_ttl_s

    async def scope(self, ticket_id: str | None) -> Scope:
        if not ticket_id or not TICKET_ID.match(ticket_id):
            raise ToolInputError("missing or invalid ticket scope")
        cached = self._scope_cache.get(ticket_id)
        if cached and time.monotonic() - cached[0] < self._ttl:
            return cached[1]
        ticket = await self.payments.get_ticket(ticket_id)
        if ticket is None:
            raise ToolInputError("unknown ticket")
        s = Scope(ticket_id, ticket["customer_id"])
        self._scope_cache[ticket_id] = (time.monotonic(), s)
        return s

    @staticmethod
    def _require_own_customer(scope: Scope, customer_id: str) -> None:
        if customer_id != scope.customer_id:
            raise ToolInputError("access denied: tools can only read the ticket's own customer")

    async def _own_payment(self, scope: Scope, payment_id: str) -> dict[str, Any]:
        if not OBJECT_ID.match(payment_id or ""):
            raise ToolInputError("invalid payment_id")
        p = await self.payments.get_payment(payment_id)
        if p is None or p["customer_id"] != scope.customer_id:
            raise ToolInputError(f"payment {payment_id} not found for this customer")
        return p

    async def get_payment(self, scope: Scope, payment_id: str) -> dict[str, Any]:
        return {"payment": trim_payment(await self._own_payment(scope, payment_id))}

    async def find_payments(self, scope: Scope, customer_id: str, days: int = 30) -> dict[str, Any]:
        self._require_own_customer(scope, customer_id)
        if not 1 <= days <= 180:
            raise ToolInputError("days must be between 1 and 180")
        data = await self.payments.customer_payments(customer_id, days)
        return {"customer_id": customer_id, "days": days,
                "payments": [trim_payment(p) for p in data.get("payments", [])]}

    async def get_refund_history(self, scope: Scope, customer_id: str) -> dict[str, Any]:
        self._require_own_customer(scope, customer_id)
        data = await self.payments.customer_refunds(customer_id)
        refunds = [_trim_refund(r) for r in data.get("refunds", [])]
        return {"customer_id": customer_id, "refunds": refunds}

    async def search_policy(self, scope: Scope, query: str, k: int = 4) -> dict[str, Any]:
        query = (query or "").strip()
        if not query or len(query) > 500:
            raise ToolInputError("query must be 1-500 characters")
        k = max(1, min(int(k), 6))
        return {"chunks": await self.policy.search(query, k)}

    async def propose_refund(self, scope: Scope, **p: Any) -> dict[str, Any]:
        """Stores a proposal for the scoped ticket. Moves no money."""
        if p.get("action") not in ACTIONS:
            raise ToolInputError(f"action must be one of {sorted(ACTIONS)}")
        if p.get("category") not in CATEGORIES:
            raise ToolInputError(f"category must be one of {sorted(CATEGORIES)}")
        payment_id = p.get("payment_id")
        if payment_id:
            await self._own_payment(scope, payment_id)
        elif p["action"] in ("full_refund", "partial_refund"):
            raise ToolInputError("refund actions need a payment_id")
        body = {"ticket_id": scope.ticket_id, **p}
        stored = await self.payments.store_proposal(body)
        return {"proposal_id": stored["id"], "ticket_id": stored["ticket_id"], "action": stored["action"],
                "amount_paise": stored["amount_paise"], "payment_id": stored.get("payment_id"),
                # False when an earlier proposal for this ticket already existed and was kept.
                "created": bool(stored.get("created", True))}
