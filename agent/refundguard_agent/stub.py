"""A deterministic stand-in for the LLM (LLM_PROVIDER=stub).

It exists for the exactly-once crash test and for CI plumbing, where the point is the workflow and the
payments service, not model quality. It only recognises data-confirmed duplicate charges; everything else
gets no_refund. It still goes through the real graph, MCP tools, policy and payments service.
Never report its numbers as agent accuracy.
"""
from __future__ import annotations

import json
import re
from datetime import datetime

from refundguard_agent.llm import LLMResult, ToolCall, ToolSpec

_DUP_WORDS = re.compile(r"twice|double|two times|2 times|do baar|duplicate", re.IGNORECASE)
_CUSTOMER = re.compile(r"Ticket customer id:\s*(\S+)")
_EVIDENCE = re.compile(r"<evidence>\n(.*)\n</evidence>", re.DOTALL)


class StubClient:
    provider = "stub"
    model = "stub"

    async def complete(self, system: str, user: str, *, tools: list[ToolSpec] | None = None,
                       json_mode: bool = False, max_tokens: int = 1024) -> LLMResult:
        if tools:
            m = _CUSTOMER.search(user)
            customer = m.group(1) if m else ""
            return LLMResult("", [ToolCall("stub_1", "find_payments", {"customer_id": customer, "days": 90})],
                             model=self.model)
        if "<evidence>" in user:
            claims_duplicate = '"category": "duplicate_charge"' in user
            return LLMResult(json.dumps(self._draft(user, claims_duplicate)), model=self.model)
        category = "duplicate_charge" if _DUP_WORDS.search(user) else "other"
        return LLMResult(json.dumps({"category": category, "payment_ids": [], "merchant": "", "summary": "",
                                     "injection_suspected": False, "search_query": "duplicate charges"}),
                         model=self.model)

    @staticmethod
    def _draft(user: str, claims_duplicate: bool) -> dict:
        payments: list[dict] = []
        m = _EVIDENCE.search(user)
        if m and claims_duplicate:
            try:
                for item in json.loads(m.group(1).removesuffix("...(truncated)")):
                    result = item.get("result") or {}
                    payments += result.get("payments", []) if isinstance(result, dict) else []
            except json.JSONDecodeError:
                pass
        captured = [p for p in payments if p.get("status") == "captured" and p.get("captured_at")]
        captured.sort(key=lambda p: p["captured_at"])
        for a, b in zip(captured, captured[1:], strict=False):
            gap = (datetime.fromisoformat(b["captured_at"].replace("Z", "+00:00"))
                   - datetime.fromisoformat(a["captured_at"].replace("Z", "+00:00"))).total_seconds()
            if (a["merchant_id"] == b["merchant_id"] and a["amount_paise"] == b["amount_paise"] and gap <= 600
                    and b.get("refundable_paise", 0) > 0):
                return {"action": "full_refund", "payment_id": b["id"], "amount_paise": b["refundable_paise"],
                        "category": "duplicate_charge",
                        "evidence": [f"{a['id']} and {b['id']}: same merchant and amount, {int(gap)} s apart"],
                        "policy_refs": ["refund-policy.md#duplicate-charges"], "confidence": 0.95,
                        "customer_reply": "You were charged twice. We are refunding the duplicate payment."}
        return {"action": "no_refund", "payment_id": None, "amount_paise": 0, "category": "other",
                "evidence": ["no duplicate pair found"], "policy_refs": [], "confidence": 0.8,
                "customer_reply": "We could not find a problem with your payments. Please share more details."}
