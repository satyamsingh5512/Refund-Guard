"""RefundWorkflow: agent -> policy -> (human approval) -> refund, exactly once.

Workflow code is deterministic: no clocks, randomness or I/O here. All of that is in activities.
"""
from __future__ import annotations

from datetime import timedelta

from temporalio import workflow
from temporalio.common import RetryPolicy
from temporalio.exceptions import ActivityError

with workflow.unsafe.imports_passed_through():
    from refundguard_worker.activities import RefundActivities
    from refundguard_worker.shared import (
        AgentOutput,
        DecisionSignal,
        ExecuteRefundInput,
        MarkTicketInput,
        PolicyOutput,
        RefundOutput,
    )

APPROVAL_TIMEOUT = timedelta(hours=24)
QUICK = dict(start_to_close_timeout=timedelta(seconds=30),
             retry_policy=RetryPolicy(maximum_attempts=10, maximum_interval=timedelta(seconds=30)))


@workflow.defn(name="RefundWorkflow")
class RefundWorkflow:
    def __init__(self) -> None:
        self._decision: DecisionSignal | None = None
        self._stage = "started"

    @workflow.signal(name="decision")
    async def decision(self, signal: DecisionSignal) -> None:
        # The first decision counts; a double click in the console cannot flip it.
        if self._decision is None:
            self._decision = signal

    @workflow.query(name="stage")
    def stage(self) -> str:
        return self._stage

    async def _mark(self, ticket_id: str, status: str, expire_decision_id: int | None = None,
                    **details: object) -> None:
        await workflow.execute_activity_method(
            RefundActivities.mark_ticket, MarkTicketInput(ticket_id, status, dict(details), expire_decision_id),
            **QUICK)

    @workflow.run
    async def run(self, ticket_id: str) -> str:
        await self._mark(ticket_id, "running")

        self._stage = "agent"
        try:
            proposal: AgentOutput = await workflow.execute_activity_method(
                RefundActivities.run_agent, ticket_id,
                start_to_close_timeout=timedelta(minutes=2),
                heartbeat_timeout=timedelta(seconds=20),
                # Crash-induced heartbeat timeouts count as attempts too, hence 5 rather than 3.
                retry_policy=RetryPolicy(maximum_attempts=5))
        except ActivityError:
            await self._mark(ticket_id, "escalated", reason="agent_failed")
            return "escalated"

        self._stage = "policy"
        verdict: PolicyOutput = await workflow.execute_activity_method(
            RefundActivities.check_policy, proposal, **QUICK)

        if verdict.result == "no_action":
            status = "escalated" if proposal.action == "escalate" else "replied"
            await self._mark(ticket_id, status, action=proposal.action)
            return status
        if verdict.result == "block":
            await self._mark(ticket_id, "blocked", stage="policy")
            return "blocked"

        approver = "policy:auto_approve"
        if verdict.result == "needs_human":
            self._stage = "awaiting_approval"
            await self._mark(ticket_id, "awaiting_approval", decision_id=verdict.decision_id)
            try:
                # Durable timer: survives worker restarts; with time skipping, tests run it in seconds.
                await workflow.wait_condition(lambda: self._decision is not None, timeout=APPROVAL_TIMEOUT)
            except TimeoutError:
                await self._mark(ticket_id, "escalated", expire_decision_id=verdict.decision_id,
                                 reason="approval_timeout")
                return "escalated"
            assert self._decision is not None
            if not self._decision.approved:
                await self._mark(ticket_id, "rejected", approver=self._decision.approver)
                return "rejected"
            approver = self._decision.approver

        self._stage = "refunding"
        assert proposal.payment_id is not None
        # Same workflow id -> same key on every retry, so the payments service refunds at most once.
        key = f"refund-{workflow.info().workflow_id}"
        result: RefundOutput = await workflow.execute_activity_method(
            RefundActivities.execute_refund,
            ExecuteRefundInput(ticket_id=ticket_id, customer_id=proposal.customer_id,
                               payment_id=proposal.payment_id, amount_paise=proposal.amount_paise,
                               reason=f"{proposal.category} (ticket {ticket_id})", approved_by=approver,
                               idempotency_key=key),
            start_to_close_timeout=timedelta(seconds=15),
            retry_policy=RetryPolicy(maximum_attempts=50, maximum_interval=timedelta(seconds=20)))
        if not result.ok:
            await self._mark(ticket_id, "blocked", stage="payments", error=result.error or "")
            return "blocked"
        self._stage = "done"
        await self._mark(ticket_id, "refunded", refund_id=result.refund_id or "", replayed=result.replayed)
        return "refunded"
