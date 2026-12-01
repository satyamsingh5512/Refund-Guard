"""The agent graph.

    classify_ticket -> gather_evidence (tool calls) -> check_policy_docs -> draft_proposal -> END

One LLM call each in classify, gather and draft (3 total). At most 6 tool calls (gather gets 5, the policy
search 1). A token budget on top. Hitting any cap, an LLM error, invalid output, or a refund for a payment
the tools never returned all end in `escalate`. The agent has no tool that moves money.
"""
from __future__ import annotations

import json
import logging
import re
import time
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any, TypedDict

from langgraph.graph import END, START, StateGraph

from refundguard_agent.config import Caps, cost_usd
from refundguard_agent.llm import LLMClient, LLMError, LLMResult, ToolCall, ToolSpec
from refundguard_agent.prompts import PromptSet, untrusted
from refundguard_agent.schema import CATEGORIES, Proposal, escalate, extract_json, parse_proposal, proposal_json_schema
from refundguard_agent.tools import READ_TOOLS, ToolBackend, ToolOutcome
from refundguard_agent.tracing import _NoopObs, _Obs

log = logging.getLogger(__name__)
_ID = re.compile(r"^[A-Za-z0-9_]{1,64}$")
MAX_EVIDENCE_CHARS = 14_000

DEFAULT_QUERIES = {
    "duplicate_charge": "duplicate charges charged twice same amount",
    "not_received": "refund not received already refunded pending",
    "quality": "missing or damaged items partial refund refund window",
    "fraud_claim": "unauthorized or fraudulent payments escalate",
    "other": "unclear requests instructions inside tickets",
}


class AgentState(TypedDict, total=False):
    ticket: dict[str, Any]
    classification: dict[str, Any]
    evidence: list[dict[str, Any]]
    seen_payment_ids: list[str]
    policy: list[dict[str, Any]]
    proposal: dict[str, Any]
    notes: list[str]
    invalid_output: bool


class CapHit(Exception):
    pass


@dataclass
class Budget:
    caps: Caps
    llm_calls: int = 0
    tool_calls: int = 0
    tokens_in: int = 0
    tokens_out: int = 0
    cost_usd: float | None = 0.0
    hit: str | None = None
    tool_log: list[dict[str, Any]] = field(default_factory=list)

    def charge_llm(self, model: str, res: LLMResult) -> None:
        self.tokens_in += res.tokens_in
        self.tokens_out += res.tokens_out
        c = cost_usd(model, res.tokens_in, res.tokens_out)
        self.cost_usd = None if (c is None or self.cost_usd is None) else round(self.cost_usd + c, 6)
        if self.tokens_in + self.tokens_out > self.caps.max_total_tokens:
            self.hit = self.hit or "token_budget"


@dataclass
class Deps:
    llm: LLMClient
    tools: ToolBackend
    prompts: PromptSet
    caps: Caps
    trace: _Obs | _NoopObs
    budget: Budget
    now: datetime


def _age_days(captured_at: Any, now: datetime) -> float | None:
    if not isinstance(captured_at, str):
        return None
    try:
        t = datetime.fromisoformat(captured_at.replace("Z", "+00:00"))
    except ValueError:
        return None
    return round((now - t).total_seconds() / 86_400, 1)


def _enrich(data: Any, now: datetime, seen: set[str]) -> Any:
    """Adds age_days to payments and collects the payment ids the tools actually returned."""
    if isinstance(data, dict):
        out = {k: _enrich(v, now, seen) for k, v in data.items()}
        if "merchant_id" in data and "amount_paise" in data and isinstance(data.get("id"), str):
            seen.add(data["id"])
            age = _age_days(data.get("captured_at"), now)
            if age is not None:
                out["age_days"] = age
        if isinstance(data.get("payment_id"), str) and "amount_paise" in data:
            seen.add(data["payment_id"])
        return out
    if isinstance(data, list):
        return [_enrich(v, now, seen) for v in data]
    return data


async def _llm(d: Deps, node: str, system: str, user: str, *, tools: list[ToolSpec] | None = None,
               json_mode: bool = False, max_tokens: int = 1024) -> LLMResult:
    if d.budget.llm_calls >= d.caps.max_llm_calls:
        d.budget.hit = d.budget.hit or "llm_calls"
        raise CapHit("llm_calls")
    d.budget.llm_calls += 1
    with d.trace.child(f"{node}.llm", as_type="generation", model=d.llm.model,
                       input={"system": system, "user": user}) as gen:
        res = await d.llm.complete(system, user, tools=tools, json_mode=json_mode, max_tokens=max_tokens)
        d.budget.charge_llm(d.llm.model, res)
        gen.update(output={"text": res.text, "tool_calls": [c.__dict__ for c in res.tool_calls]},
                   usage_details={"input": res.tokens_in, "output": res.tokens_out})
    return res


async def _tool(d: Deps, name: str, args: dict[str, Any]) -> ToolOutcome:
    d.budget.tool_calls += 1
    with d.trace.child(f"tool.{name}", as_type="tool", input=args) as span:
        outcome = await d.tools.call(name, args)
        span.update(output=outcome.data if outcome.ok else {"error": outcome.error},
                    metadata={"latency_ms": outcome.latency_ms, "ok": outcome.ok})
    d.budget.tool_log.append({"tool": name, "args": args, "ok": outcome.ok, "latency_ms": outcome.latency_ms,
                              "error": outcome.error})
    log.info("tool call %s ok=%s latency_ms=%d", name, outcome.ok, outcome.latency_ms)
    return outcome


def build_graph(d: Deps):  # noqa: C901 - one closure per node keeps the graph readable in one place
    async def classify_ticket(state: AgentState) -> AgentState:
        ticket = state["ticket"]
        notes = list(state.get("notes", []))
        default = {"category": "other", "payment_ids": [], "merchant": "", "summary": "",
                   "injection_suspected": False, "search_query": ""}
        system, user = d.prompts.classify.render(ticket=untrusted("ticket", ticket["text"]))
        try:
            res = await _llm(d, "classify_ticket", system, user, json_mode=True, max_tokens=300)
            raw = extract_json(res.text)
        except CapHit:
            return {"classification": default, "notes": notes}
        except (LLMError, ValueError) as e:
            notes.append(f"classify failed: {str(e)[:200]}")
            return {"classification": default, "notes": notes}
        c = dict(default)
        c["category"] = raw.get("category") if raw.get("category") in CATEGORIES else "other"
        c["payment_ids"] = [p for p in raw.get("payment_ids") or [] if isinstance(p, str) and _ID.match(p)][:5]
        c["merchant"] = str(raw.get("merchant") or "")[:80]
        c["summary"] = str(raw.get("summary") or "")[:300]
        c["injection_suspected"] = bool(raw.get("injection_suspected"))
        c["search_query"] = str(raw.get("search_query") or "")[:200]
        return {"classification": c, "notes": notes}

    async def gather_evidence(state: AgentState) -> AgentState:
        ticket = state["ticket"]
        notes = list(state.get("notes", []))
        limit = max(0, d.caps.max_tool_calls - 1)  # keep one call for the policy search
        calls: list[ToolCall] = []
        if not d.budget.hit:
            specs = [t for t in await d.tools.list_tools() if t.name in READ_TOOLS]
            system, user = d.prompts.gather.render(
                max_calls=str(limit), customer_id=ticket["customer_id"],
                classification=json.dumps(state.get("classification", {})),
                ticket=untrusted("ticket", ticket["text"]))
            try:
                res = await _llm(d, "gather_evidence", system, user, tools=specs, max_tokens=500)
                calls = res.tool_calls
            except CapHit:
                pass
            except LLMError as e:
                notes.append(f"gather llm failed: {str(e)[:200]}")
        ignored = [c.name for c in calls if c.name not in READ_TOOLS]
        if ignored:
            notes.append(f"ignored tool requests outside the read-only set: {ignored}")
        calls = [c for c in calls if c.name in READ_TOOLS]
        if len(calls) > limit:
            d.budget.hit = d.budget.hit or "tool_calls"
            notes.append(f"model asked for {len(calls)} tool calls; cap is {limit}")
            calls = calls[:limit]
        # Safety net: always look at the ticket customer's own recent payments (a call for some other
        # customer id does not count; the server refuses it).
        own = ticket["customer_id"]
        if not any(c.name == "find_payments" and c.arguments.get("customer_id") == own for c in calls) \
                and len(calls) < limit:
            calls.append(ToolCall("auto", "find_payments", {"customer_id": own, "days": 90}))

        seen: set[str] = set(state.get("seen_payment_ids", []))
        evidence = list(state.get("evidence", []))
        for c in calls:
            outcome = await _tool(d, c.name, c.arguments)
            item = outcome.as_evidence()
            if outcome.ok:
                item["result"] = _enrich(outcome.data, d.now, seen)
            evidence.append(item)
        return {"evidence": evidence, "seen_payment_ids": sorted(seen), "notes": notes}

    async def check_policy_docs(state: AgentState) -> AgentState:
        if d.budget.hit:
            return {}
        if d.budget.tool_calls >= d.caps.max_tool_calls:
            d.budget.hit = "tool_calls"
            return {}
        c = state.get("classification", {})
        query = c.get("search_query") or DEFAULT_QUERIES.get(c.get("category", "other"), DEFAULT_QUERIES["other"])
        outcome = await _tool(d, "search_policy", {"query": query, "k": 4})
        chunks = outcome.data.get("chunks", []) if outcome.ok and isinstance(outcome.data, dict) else []
        notes = list(state.get("notes", []))
        if not outcome.ok:
            notes.append(f"policy search failed: {outcome.error}")
        return {"policy": chunks, "notes": notes}

    async def draft_proposal(state: AgentState) -> AgentState:
        notes = list(state.get("notes", []))
        category = state.get("classification", {}).get("category", "other")
        if d.budget.hit:
            return {"proposal": escalate(category, f"cap hit: {d.budget.hit}").model_dump(), "notes": notes}
        evidence_text = json.dumps(state.get("evidence", []), separators=(",", ":"), default=str)
        if len(evidence_text) > MAX_EVIDENCE_CHARS:
            evidence_text = evidence_text[:MAX_EVIDENCE_CHARS] + "...(truncated)"
        evidence_text = evidence_text.replace("</evidence>", "</evidence_>")
        policy_text = "\n\n".join(f"ref: {p.get('ref')}\n{p.get('text', '')}" for p in state.get("policy", []))
        policy_text = policy_text.replace("</policy>", "</policy_>") or "(no policy excerpts found)"
        system, user = d.prompts.draft.render(
            schema=proposal_json_schema(), ticket=untrusted("ticket", state["ticket"]["text"]),
            classification=json.dumps(state.get("classification", {})), evidence=evidence_text,
            policy=policy_text, now=d.now.strftime("%Y-%m-%dT%H:%M:%SZ"))
        try:
            res = await _llm(d, "draft_proposal", system, user, json_mode=True, max_tokens=900)
        except CapHit:
            return {"proposal": escalate(category, "cap hit: llm_calls").model_dump(), "notes": notes}
        except LLMError as e:
            notes.append(f"draft llm failed: {str(e)[:200]}")
            return {"proposal": escalate(category, "llm error").model_dump(), "notes": notes}
        if d.budget.hit:
            return {"proposal": escalate(category, f"cap hit: {d.budget.hit}").model_dump(), "notes": notes}

        proposal, error = parse_proposal(res.text)
        if proposal is None:
            notes.append(f"invalid proposal output: {error}")
            return {"proposal": escalate(category, "invalid model output").model_dump(), "notes": notes,
                    "invalid_output": True}
        if proposal.is_refund and proposal.payment_id not in set(state.get("seen_payment_ids", [])):
            notes.append(f"refund proposed for {proposal.payment_id}, which no tool returned")
            return {"proposal": escalate(proposal.category, "payment not in evidence",
                                         proposal.evidence).model_dump(), "notes": notes}
        return {"proposal": proposal.model_dump(), "notes": notes}

    g = StateGraph(AgentState)
    g.add_node("classify_ticket", classify_ticket)
    g.add_node("gather_evidence", gather_evidence)
    g.add_node("check_policy_docs", check_policy_docs)
    g.add_node("draft_proposal", draft_proposal)
    g.add_edge(START, "classify_ticket")
    g.add_edge("classify_ticket", "gather_evidence")
    g.add_edge("gather_evidence", "check_policy_docs")
    g.add_edge("check_policy_docs", "draft_proposal")
    g.add_edge("draft_proposal", END)
    return g.compile()


@dataclass
class AgentResult:
    proposal: Proposal
    model: str
    prompt_version: str
    tokens_in: int
    tokens_out: int
    cost_usd: float | None
    latency_ms: int
    llm_calls: int
    tool_calls: int
    cap_hit: str | None
    invalid_output: bool
    notes: list[str]
    tool_log: list[dict[str, Any]]
    classification: dict[str, Any]
    trace_url: str | None = None

    @property
    def reasoning(self) -> str:
        parts = [f"category guess: {self.classification.get('category')}"]
        if self.classification.get("injection_suspected"):
            parts.append("classifier flagged possible prompt injection")
        parts += self.notes
        return "; ".join(parts)[:4000]


async def run_graph(ticket: dict[str, Any], llm: LLMClient, tools: ToolBackend, prompts: PromptSet,
                    caps: Caps, trace: _Obs | _NoopObs, now: datetime | None = None) -> AgentResult:
    started = time.perf_counter()
    budget = Budget(caps)
    deps = Deps(llm, tools, prompts, caps, trace, budget, now or datetime.now(UTC))
    graph = build_graph(deps)
    final: AgentState = await graph.ainvoke({"ticket": ticket, "notes": [], "evidence": [],
                                             "seen_payment_ids": []})
    proposal = Proposal.model_validate(final["proposal"])
    return AgentResult(
        proposal=proposal, model=llm.model, prompt_version=prompts.version, tokens_in=budget.tokens_in,
        tokens_out=budget.tokens_out, cost_usd=budget.cost_usd,
        latency_ms=int((time.perf_counter() - started) * 1000), llm_calls=budget.llm_calls,
        tool_calls=budget.tool_calls, cap_hit=budget.hit, invalid_output=bool(final.get("invalid_output")),
        notes=final.get("notes", []), tool_log=budget.tool_log, classification=final.get("classification", {}))
