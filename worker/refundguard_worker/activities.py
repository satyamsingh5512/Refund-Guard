"""Activities: everything with side effects (LLM calls, HTTP calls) lives here, never in workflow code,
because workflow code is replayed."""
from __future__ import annotations

import asyncio
import logging
import os
import random
from contextlib import asynccontextmanager
from datetime import UTC, datetime

from temporalio import activity
from temporalio.exceptions import ApplicationError

from refundguard_agent.llm import LLMClient
from refundguard_agent.prompts import PromptSet
from refundguard_agent.runner import run_agent as run_agent_graph
from refundguard_agent.runner import submit_proposal
from refundguard_agent.tools import McpToolBackend
from refundguard_agent.tracing import Tracer
from refundguard_worker.payments import PaymentsClient
from refundguard_worker.policy import Facts, PolicyConfig, evaluate
from refundguard_worker.shared import AgentOutput, ExecuteRefundInput, MarkTicketInput, PolicyOutput, RefundOutput

log = logging.getLogger(__name__)


@asynccontextmanager
async def heartbeating(every_s: float = 5.0):
    """Heartbeat in the background while a long activity (an LLM run) works, so that if the worker dies
    Temporal notices within the heartbeat timeout instead of waiting for the full start-to-close timeout."""
    async def beat() -> None:
        while True:
            activity.heartbeat()
            await asyncio.sleep(every_s)

    task = asyncio.create_task(beat())
    try:
        yield
    finally:
        task.cancel()


async def collect_facts(payments: PaymentsClient, customer_id: str, payment_id: str | None,
                        now: datetime) -> Facts:
    payment = await payments.get_payment(payment_id) if payment_id else None
    customer = await payments.get_customer(customer_id) or {}
    return Facts(
        ticket_customer_id=customer_id,
        payment=payment,
        customer_payments=await payments.customer_payments(customer_id, 180),
        customer_refunds=await payments.customer_refunds(customer_id),
        customer_risk_flag=bool(customer.get("risk_flag")),
        now=now,
    )


def _to_output(p: dict, customer_id: str, reused: bool) -> AgentOutput:
    return AgentOutput(proposal_id=int(p["id"]), ticket_id=p["ticket_id"], customer_id=customer_id,
                       action=p["action"], payment_id=p.get("payment_id"), amount_paise=int(p["amount_paise"]),
                       category=p["category"], confidence=float(p["confidence"]), reused=reused)


class RefundActivities:
    def __init__(self, payments: PaymentsClient, llm: LLMClient, prompts: PromptSet, policy: PolicyConfig,
                 mcp_url: str, mcp_token: str, tracer: Tracer | None = None):
        self.payments = payments
        self.llm = llm
        self.prompts = prompts
        self.policy = policy
        self.mcp_url = mcp_url
        self.mcp_token = mcp_token
        self.tracer = tracer or Tracer()
        self.chaos_rate = float(os.environ.get("CHAOS_CRASH_AFTER_REFUND_RATE", "0") or 0)

    @activity.defn
    async def run_agent(self, ticket_id: str) -> AgentOutput:
        ticket = await self.payments.get_ticket(ticket_id)
        if ticket is None:
            raise ApplicationError(f"ticket {ticket_id} not found", non_retryable=True)
        # A retry (or a replay after a crash) must not change the decision: reuse the stored proposal.
        existing = await self.payments.get_proposal(ticket_id)
        if existing is not None:
            return _to_output(existing, ticket["customer_id"], reused=True)

        async with heartbeating(), McpToolBackend(self.mcp_url, self.mcp_token, ticket_id) as tools:
            result = await run_agent_graph(
                {"id": ticket["id"], "customer_id": ticket["customer_id"], "text": ticket["text"]},
                tools, llm=self.llm, prompts=self.prompts, tracer=self.tracer)
            stored = await submit_proposal(tools, result)
        if not stored.ok:
            raise ApplicationError(f"could not store proposal: {stored.error}")
        log.info("ticket %s proposal %s (%s, %d paise), %d llm calls, %d tool calls, cap_hit=%s",
                 ticket_id, result.proposal.action, result.proposal.category, result.proposal.amount_paise,
                 result.llm_calls, result.tool_calls, result.cap_hit)
        # Read back the canonical (first) proposal; if another attempt won the race, use that one.
        canonical = await self.payments.get_proposal(ticket_id)
        if canonical is None:
            raise ApplicationError("proposal missing after store")
        return _to_output(canonical, ticket["customer_id"], reused=not stored.data.get("created", True))

    @activity.defn
    async def check_policy(self, proposal: AgentOutput) -> PolicyOutput:
        facts = await collect_facts(self.payments, proposal.customer_id, proposal.payment_id, datetime.now(UTC))
        verdict = evaluate({"action": proposal.action, "amount_paise": proposal.amount_paise,
                            "category": proposal.category, "confidence": proposal.confidence}, facts, self.policy)
        # The first recorded decision wins, so a retried activity returns the same verdict.
        stored = await self.payments.record_decision(proposal.proposal_id, verdict.result, verdict.hits)
        return PolicyOutput(result=stored["policy_result"], decision_id=int(stored["id"]),
                            hits=stored.get("rule_hits") or [])

    @activity.defn
    async def execute_refund(self, req: ExecuteRefundInput) -> RefundOutput:
        r = await self.payments.create_refund(req.idempotency_key, {
            "payment_id": req.payment_id, "customer_id": req.customer_id, "amount_paise": req.amount_paise,
            "reason": req.reason, "approved_by": req.approved_by, "ticket_id": req.ticket_id})
        if r.status_code in (200, 201):
            body = r.json()
            if self.chaos_rate and random.random() < self.chaos_rate:
                # Crash test: die after the refund committed but before Temporal hears about it.
                # The retry must get the stored response for this idempotency key, not a second refund.
                log.warning("CHAOS: exiting after refund %s for %s", body.get("refund_id"), req.ticket_id)
                os._exit(17)
            return RefundOutput(ok=True, refund_id=body.get("refund_id"), replayed=bool(body.get("idempotent_replay")))
        if r.status_code == 422:
            # A hard-limit rejection is a final answer (and is itself stored under the key). Do not retry.
            body = r.json()
            return RefundOutput(ok=False, error=body.get("error", "rejected"),
                                replayed=bool(body.get("idempotent_replay")))
        # 409 (same key still in flight), 5xx, auth problems: raise so Temporal retries with the same key.
        raise ApplicationError(f"refund call failed: {r.status_code} {r.text[:200]}")

    @activity.defn
    async def mark_ticket(self, req: MarkTicketInput) -> None:
        if req.expire_decision_id is not None:
            await self.payments.expire_decision(req.expire_decision_id)
        await self.payments.set_ticket_status(req.ticket_id, req.status, req.details)
