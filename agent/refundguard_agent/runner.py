"""Entry points used by the worker and the eval harness."""
from __future__ import annotations

from datetime import datetime
from typing import Any

from refundguard_agent.config import Caps
from refundguard_agent.graph import AgentResult, run_graph
from refundguard_agent.llm import LLMClient, make_client
from refundguard_agent.prompts import PromptSet, load_prompts
from refundguard_agent.tools import ToolBackend, ToolOutcome
from refundguard_agent.tracing import Tracer, mask_pii


async def run_agent(ticket: dict[str, Any], tools: ToolBackend, *, llm: LLMClient | None = None,
                    prompts: PromptSet | None = None, caps: Caps | None = None, tracer: Tracer | None = None,
                    now: datetime | None = None) -> AgentResult:
    """Run the graph for one ticket ({id, customer_id, text}). Never raises for model mistakes:
    those come back as an `escalate` proposal."""
    llm = llm or make_client()
    prompts = prompts or load_prompts()
    caps = caps or Caps.from_env()
    tracer = tracer or Tracer()
    with tracer.trace(ticket["id"], input=mask_pii({"ticket": ticket["text"]}),
                      metadata={"ticket_id": ticket["id"], "model": llm.model,
                                "prompt_version": prompts.version}) as root:
        result = await run_graph(ticket, llm, tools, prompts, caps, root, now)
        root.update(output=result.proposal.model_dump(),
                    metadata={"tokens_in": result.tokens_in, "tokens_out": result.tokens_out,
                              "cost_usd": result.cost_usd, "cap_hit": result.cap_hit})
        result.trace_url = tracer.trace_url(root.trace_id)
    tracer.flush()
    return result


async def submit_proposal(tools: ToolBackend, result: AgentResult) -> ToolOutcome:
    """Store the proposal through the agent's only write tool. The payments service keeps the first
    proposal per ticket, so a retried run gets the original back."""
    p = result.proposal
    return await tools.call("propose_refund", {
        "action": p.action, "payment_id": p.payment_id, "amount_paise": p.amount_paise,
        "category": p.category, "evidence": p.evidence, "policy_refs": p.policy_refs,
        "confidence": p.confidence, "customer_reply": p.customer_reply, "reasoning": result.reasoning,
        "model": result.model, "prompt_version": result.prompt_version, "tokens_in": result.tokens_in,
        "tokens_out": result.tokens_out, "cost_usd": result.cost_usd, "latency_ms": result.latency_ms,
        "trace_url": result.trace_url,
    })
