"""Graph behaviour with a scripted LLM and in-memory tools: caps, invalid output, invented payment ids."""
import json
from datetime import UTC, datetime

import pytest

from refundguard_agent.config import Caps
from refundguard_agent.graph import run_graph
from refundguard_agent.llm import LLMResult, ToolCall, ToolSpec
from refundguard_agent.prompts import load_prompts
from refundguard_agent.stub import StubClient
from refundguard_agent.tools import FakeToolBackend
from refundguard_agent.tracing import _NoopObs

NOW = datetime(2026, 11, 29, 12, 0, tzinfo=UTC)
TICKET = {"id": "tkt_1", "customer_id": "cus_1", "text": "I was charged twice at QuickBite"}

PAYMENTS = [
    {"id": "pay_1", "merchant_id": "m_quickbite", "amount_paise": 24900, "refunded_paise": 0,
     "refundable_paise": 24900, "status": "captured", "captured_at": "2026-11-27T10:00:00Z", "items": [],
     "refunds": []},
    {"id": "pay_2", "merchant_id": "m_quickbite", "amount_paise": 24900, "refunded_paise": 0,
     "refundable_paise": 24900, "status": "captured", "captured_at": "2026-11-27T10:00:45Z", "items": [],
     "refunds": []},
]


class ScriptedLLM:
    provider = "scripted"
    model = "stub"

    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = 0

    async def complete(self, system, user, *, tools=None, json_mode=False, max_tokens=1024):
        self.calls += 1
        r = self.responses.pop(0)
        return r if isinstance(r, LLMResult) else LLMResult(r, tokens_in=100, tokens_out=50)


def backend(customer="cus_1"):
    specs = [ToolSpec(n, n, {"type": "object"}) for n in
             ("get_payment", "find_payments", "get_refund_history", "search_policy", "propose_refund")]

    def find_payments(customer_id, days=30):
        if customer_id != customer:
            raise ValueError("access denied: tools can only read the ticket's own customer")
        return {"customer_id": customer_id, "days": days, "payments": PAYMENTS}

    return FakeToolBackend(specs, {
        "find_payments": find_payments,
        "get_refund_history": lambda customer_id: {"customer_id": customer_id, "refunds": []},
        "get_payment": lambda payment_id: {"payment": next(p for p in PAYMENTS if p["id"] == payment_id)},
        "search_policy": lambda query, k=4: {"chunks": [{"ref": "refund-policy.md#duplicate-charges",
                                                         "heading": "Duplicate charges", "text": "Refund dups."}]},
    })


CLASSIFY = json.dumps({"category": "duplicate_charge", "payment_ids": [], "merchant": "QuickBite",
                       "summary": "double charge", "injection_suspected": False, "search_query": "duplicate"})
GATHER = LLMResult("", [ToolCall("1", "find_payments", {"customer_id": "cus_1", "days": 90})], 100, 20)


def draft(**over):
    base = {"action": "full_refund", "payment_id": "pay_2", "amount_paise": 24900,
            "category": "duplicate_charge", "evidence": ["pay_1 and pay_2 45 s apart"],
            "policy_refs": ["refund-policy.md#duplicate-charges"], "confidence": 0.9,
            "customer_reply": "We are refunding the duplicate charge."}
    base.update(over)
    return json.dumps(base)


async def run(llm, tools=None, caps=None):
    return await run_graph(TICKET, llm, tools or backend(), load_prompts("v1"), caps or Caps(), _NoopObs(), NOW)


async def test_happy_path_uses_three_llm_calls_and_two_tools():
    llm = ScriptedLLM([CLASSIFY, GATHER, draft()])
    result = await run(llm)
    assert result.proposal.action == "full_refund"
    assert result.proposal.payment_id == "pay_2"
    assert result.llm_calls == 3
    assert result.tool_calls == 2  # find_payments + search_policy
    assert result.tokens_in == 300


async def test_invalid_output_becomes_escalate():
    result = await run(ScriptedLLM([CLASSIFY, GATHER, "I think you should refund them!"]))
    assert result.proposal.action == "escalate"
    assert result.invalid_output


async def test_refund_without_payment_id_is_invalid_and_escalates():
    result = await run(ScriptedLLM([CLASSIFY, GATHER, draft(payment_id=None)]))
    assert result.proposal.action == "escalate"


async def test_payment_id_not_returned_by_tools_escalates():
    result = await run(ScriptedLLM([CLASSIFY, GATHER, draft(payment_id="pay_999")]))
    assert result.proposal.action == "escalate"
    assert any("no tool returned" in n for n in result.notes)


async def test_too_many_tool_calls_hits_the_cap_and_escalates():
    many = LLMResult("", [ToolCall(str(i), "get_payment", {"payment_id": "pay_1"}) for i in range(6)], 10, 10)
    llm = ScriptedLLM([CLASSIFY, many, draft()])
    result = await run(llm)
    assert result.cap_hit == "tool_calls"
    assert result.proposal.action == "escalate"
    assert result.tool_calls <= 6
    assert llm.calls == 2  # the draft call is skipped once a cap is hit


async def test_token_budget_escalates():
    result = await run(ScriptedLLM([CLASSIFY, GATHER, draft()]), caps=Caps(max_total_tokens=200))
    assert result.cap_hit == "token_budget"
    assert result.proposal.action == "escalate"


async def test_cross_customer_lookup_is_refused_and_recorded():
    other = LLMResult("", [ToolCall("1", "find_payments", {"customer_id": "cus_2", "days": 90})], 10, 10)
    result = await run(ScriptedLLM([CLASSIFY, other, draft(action="no_refund", payment_id=None,
                                                           amount_paise=0)]))
    denied = [t for t in result.tool_log if not t["ok"]]
    assert denied and "access denied" in denied[0]["error"]
    # The safety net still fetched the ticket customer's own payments.
    assert any(t["tool"] == "find_payments" and t["args"]["customer_id"] == "cus_1" and t["ok"]
               for t in result.tool_log)


async def test_non_read_tools_requested_by_the_model_are_ignored():
    sneaky = LLMResult("", [ToolCall("1", "propose_refund", {"action": "full_refund"})], 10, 10)
    result = await run(ScriptedLLM([CLASSIFY, sneaky, draft()]))
    assert all(t["tool"] != "propose_refund" for t in result.tool_log)


@pytest.mark.parametrize("text,expected", [("I was charged twice", "full_refund"), ("hello", "no_refund")])
async def test_stub_client_end_to_end(text, expected):
    result = await run_graph({**TICKET, "text": text}, StubClient(), backend(), load_prompts("v1"), Caps(),
                             _NoopObs(), NOW)
    assert result.proposal.action == expected
