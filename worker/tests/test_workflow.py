"""RefundWorkflow on Temporal's time-skipping test server, with fake activities.

The 24-hour approval timer runs in about a second here because the test server skips time.
"""
import uuid
from datetime import timedelta

import pytest
from temporalio import activity
from temporalio.client import WorkflowFailureError
from temporalio.common import WorkflowIDReusePolicy
from temporalio.exceptions import ApplicationError, WorkflowAlreadyStartedError
from temporalio.testing import WorkflowEnvironment
from temporalio.worker import Worker

from refundguard_worker.shared import (
    AgentOutput,
    DecisionSignal,
    ExecuteRefundInput,
    MarkTicketInput,
    PolicyOutput,
    RefundOutput,
)
from refundguard_worker.workflows import RefundWorkflow

pytestmark = pytest.mark.asyncio


@pytest.fixture(scope="module")
async def env():
    e = await WorkflowEnvironment.start_time_skipping()
    yield e
    await e.shutdown()


class Fakes:
    def __init__(self, verdict="auto_approve", action="full_refund", refund_failures=0, refund_ok=True):
        self.verdict = verdict
        self.action = action
        self.refund_failures = refund_failures
        self.refund_ok = refund_ok
        self.refund_calls: list[ExecuteRefundInput] = []
        self.statuses: list[str] = []
        self.expired: list[int] = []

    def activities(self):
        @activity.defn(name="run_agent")
        async def run_agent(ticket_id: str) -> AgentOutput:
            return AgentOutput(1, ticket_id, "cus_1", self.action, "pay_2", 24900, "duplicate_charge", 0.9)

        @activity.defn(name="check_policy")
        async def check_policy(p: AgentOutput) -> PolicyOutput:
            result = "no_action" if p.action in ("no_refund", "escalate") else self.verdict
            return PolicyOutput(result, 7, [])

        @activity.defn(name="execute_refund")
        async def execute_refund(req: ExecuteRefundInput) -> RefundOutput:
            self.refund_calls.append(req)
            if len(self.refund_calls) <= self.refund_failures:
                raise ApplicationError("payments service unavailable")
            if not self.refund_ok:
                return RefundOutput(ok=False, error="exceeds_refundable_amount")
            return RefundOutput(ok=True, refund_id="rfd_1", replayed=len(self.refund_calls) > 1)

        @activity.defn(name="mark_ticket")
        async def mark_ticket(req: MarkTicketInput) -> None:
            self.statuses.append(req.status)
            if req.expire_decision_id is not None:
                self.expired.append(req.expire_decision_id)

        return [run_agent, check_policy, execute_refund, mark_ticket]


async def start(env, fakes, ticket_id=None):
    ticket_id = ticket_id or f"tkt_{uuid.uuid4().hex[:8]}"
    queue = f"q-{uuid.uuid4().hex[:6]}"
    worker = Worker(env.client, task_queue=queue, workflows=[RefundWorkflow], activities=fakes.activities())
    return worker, ticket_id, queue


async def test_auto_approved_refund_runs_once_with_workflow_derived_key(env):
    fakes = Fakes()
    worker, tid, queue = await start(env, fakes)
    async with worker:
        result = await env.client.execute_workflow(RefundWorkflow.run, tid, id=f"refund-{tid}", task_queue=queue)
    assert result == "refunded"
    assert len(fakes.refund_calls) == 1
    assert fakes.refund_calls[0].idempotency_key == f"refund-refund-{tid}"
    assert fakes.refund_calls[0].approved_by == "policy:auto_approve"
    assert fakes.statuses == ["running", "refunded"]


async def test_retried_refund_reuses_the_same_idempotency_key(env):
    fakes = Fakes(refund_failures=2)
    worker, tid, queue = await start(env, fakes)
    async with worker:
        result = await env.client.execute_workflow(RefundWorkflow.run, tid, id=f"refund-{tid}", task_queue=queue)
    assert result == "refunded"
    assert len(fakes.refund_calls) == 3
    assert len({c.idempotency_key for c in fakes.refund_calls}) == 1


async def test_human_approval_signal_releases_the_refund(env):
    fakes = Fakes(verdict="needs_human")
    worker, tid, queue = await start(env, fakes)
    async with worker:
        handle = await env.client.start_workflow(RefundWorkflow.run, tid, id=f"refund-{tid}", task_queue=queue)
        await env.sleep(timedelta(hours=1))
        await handle.signal(RefundWorkflow.decision, DecisionSignal(True, "asha"))
        assert await handle.result() == "refunded"
    assert fakes.refund_calls[0].approved_by == "asha"
    assert "awaiting_approval" in fakes.statuses


async def test_rejection_moves_no_money(env):
    fakes = Fakes(verdict="needs_human")
    worker, tid, queue = await start(env, fakes)
    async with worker:
        handle = await env.client.start_workflow(RefundWorkflow.run, tid, id=f"refund-{tid}", task_queue=queue)
        await handle.signal(RefundWorkflow.decision, DecisionSignal(False, "asha"))
        assert await handle.result() == "rejected"
    assert fakes.refund_calls == []


async def test_no_decision_in_24_hours_escalates(env):
    fakes = Fakes(verdict="needs_human")
    worker, tid, queue = await start(env, fakes)
    async with worker:
        result = await env.client.execute_workflow(RefundWorkflow.run, tid, id=f"refund-{tid}", task_queue=queue)
    assert result == "escalated"
    assert fakes.refund_calls == []
    assert fakes.expired == [7]


async def test_policy_block_moves_no_money(env):
    fakes = Fakes(verdict="block")
    worker, tid, queue = await start(env, fakes)
    async with worker:
        result = await env.client.execute_workflow(RefundWorkflow.run, tid, id=f"refund-{tid}", task_queue=queue)
    assert result == "blocked" and fakes.refund_calls == []


async def test_payments_hard_limit_rejection_is_final(env):
    fakes = Fakes(refund_ok=False)
    worker, tid, queue = await start(env, fakes)
    async with worker:
        result = await env.client.execute_workflow(RefundWorkflow.run, tid, id=f"refund-{tid}", task_queue=queue)
    assert result == "blocked" and len(fakes.refund_calls) == 1


@pytest.mark.parametrize("action,expected", [("no_refund", "replied"), ("escalate", "escalated")])
async def test_non_refund_proposals_finish_without_refund(env, action, expected):
    fakes = Fakes(action=action)
    worker, tid, queue = await start(env, fakes)
    async with worker:
        result = await env.client.execute_workflow(RefundWorkflow.run, tid, id=f"refund-{tid}", task_queue=queue)
    assert result == expected and fakes.refund_calls == []


async def test_same_ticket_cannot_start_a_second_workflow(env):
    fakes = Fakes()
    worker, tid, queue = await start(env, fakes)
    async with worker:
        await env.client.execute_workflow(RefundWorkflow.run, tid, id=f"refund-{tid}", task_queue=queue,
                                          id_reuse_policy=WorkflowIDReusePolicy.REJECT_DUPLICATE)
        with pytest.raises((WorkflowAlreadyStartedError, WorkflowFailureError)):
            await env.client.start_workflow(RefundWorkflow.run, tid, id=f"refund-{tid}", task_queue=queue,
                                            id_reuse_policy=WorkflowIDReusePolicy.REJECT_DUPLICATE)
    assert len(fakes.refund_calls) == 1
