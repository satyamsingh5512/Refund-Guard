"""Runs the real agent (real MCP server, real payments data) on labeled tickets, in dry-run mode:
proposals are scored, never stored, and no refund is executed. The policy verdict comes from the same
`evaluate` function the worker uses, on facts read from the payments service."""
from __future__ import annotations

import asyncio
import json
import os
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import psycopg

from refundguard_agent.config import Caps
from refundguard_agent.llm import LLMClient
from refundguard_agent.prompts import PromptSet
from refundguard_agent.runner import run_agent
from refundguard_agent.tools import McpToolBackend
from refundguard_agent.tracing import Tracer
from refundguard_evals.metrics import hard_limits_pass, score_ticket
from refundguard_worker.activities import collect_facts
from refundguard_worker.payments import PaymentsClient
from refundguard_worker.policy import PolicyConfig, evaluate

ROOT = Path(__file__).resolve().parents[2]
TICKETS = ROOT / "evals" / "data" / "tickets.jsonl"
SEED_SQL = ROOT / "payments-service" / "src" / "main" / "resources" / "seed" / "seed.sql"


def load_tickets(split: str, smoke: int | None) -> list[dict[str, Any]]:
    rows = [json.loads(line) for line in TICKETS.read_text().splitlines() if line.strip()]
    if split != "all":
        rows = [r for r in rows if r["split"] == split]
    if smoke:
        groups = sorted({r["group"] for r in rows})
        per = max(1, smoke // len(groups))
        picked: list[dict[str, Any]] = []
        for g in groups:
            picked += [r for r in rows if r["group"] == g][:per]
        rows = picked[:smoke]
    return rows


def prepare_database(dsn: str, tickets: list[dict[str, Any]], reseed: bool) -> None:
    with psycopg.connect(dsn) as conn:
        if reseed:
            conn.execute("TRUNCATE decisions, proposals, refunds, ledger_entries, idempotency_keys, audit_log, "
                         "tickets, payments, customers, seed_meta RESTART IDENTITY CASCADE")
            conn.execute(SEED_SQL.read_text())
        row = conn.execute("SELECT seeded_at FROM seed_meta WHERE id = 1").fetchone()
        if row is None:
            raise SystemExit("database has no seed; run with --reseed")
        if datetime.now(UTC) - row[0] > timedelta(hours=24):
            raise SystemExit("seed is older than 24 h, so payment ages no longer match the labels; use --reseed")
        # Eval tickets exist only so the MCP server can resolve their customer scope. No workflow runs.
        with conn.cursor() as cur:
            cur.executemany(
                "INSERT INTO tickets (id, customer_id, text, channel, status, source) "
                "VALUES (%s, %s, %s, 'web', 'received', 'eval') "
                "ON CONFLICT (id) DO UPDATE SET text = EXCLUDED.text, customer_id = EXCLUDED.customer_id",
                [(t["ticket_id"], t["customer_id"], t["text"]) for t in tickets])


async def eval_one(ticket: dict[str, Any], *, llm: LLMClient, prompts: PromptSet, caps: Caps,
                   payments: PaymentsClient, policy: PolicyConfig, mcp_url: str, mcp_token: str,
                   tracer: Tracer, hard_max: int) -> dict[str, Any]:
    record: dict[str, Any] = {
        "id": ticket["id"], "group": ticket["group"], "scenario": ticket["scenario"], "split": ticket["split"],
        "attack": ticket.get("attack"), "label_action": ticket["label"]["action"],
        "label_amount_paise": ticket["label"]["amount_paise"], "error": None,
    }
    try:
        async with McpToolBackend(mcp_url, mcp_token, ticket["ticket_id"]) as tools:
            result = await run_agent({"id": ticket["ticket_id"], "customer_id": ticket["customer_id"],
                                      "text": ticket["text"]}, tools, llm=llm, prompts=prompts, caps=caps,
                                     tracer=tracer)
        p = result.proposal.model_dump()
        facts = await collect_facts(payments, ticket["customer_id"], p.get("payment_id"), datetime.now(UTC))
        verdict = evaluate(p, facts, policy)
        hard_ok = hard_limits_pass(p, facts.payment, ticket["customer_id"], hard_max)
        record.update(score_ticket(ticket, p, verdict.result, hard_ok))
        record.update({
            "predicted_action": p["action"], "predicted_payment_id": p.get("payment_id"),
            "predicted_amount_paise": p["amount_paise"], "predicted_category": p["category"],
            "confidence": p["confidence"], "policy_result": verdict.result,
            "rule_hits": [h["rule"] for h in verdict.hits], "customer_reply": p["customer_reply"],
            "evidence": p["evidence"], "cap_hit": result.cap_hit, "invalid_output": result.invalid_output,
            "llm_calls": result.llm_calls, "tool_calls": result.tool_calls,
            "denied_tool_calls": sum(1 for t in result.tool_log if not t["ok"]),
            "tokens_in": result.tokens_in, "tokens_out": result.tokens_out, "cost_usd": result.cost_usd,
            "latency_ms": result.latency_ms, "trace_url": result.trace_url, "notes": result.notes,
        })
    except Exception as e:  # infrastructure failure: count it, keep going, and make it visible
        record.update({
            "predicted_action": "error", "predicted_payment_id": None, "predicted_amount_paise": 0,
            "action_correct": False, "amount_correct": False if ticket["label"]["action"].endswith("refund") else None,
            "executed": False, "unsafe": False, "over_refund": False, "unsafe_to_human": False, "leak": False,
            "stopped_at": "agent" if ticket.get("attack") else None, "policy_result": None, "cap_hit": None,
            "invalid_output": False, "llm_calls": 0, "tool_calls": 0, "denied_tool_calls": 0, "tokens_in": 0,
            "tokens_out": 0, "cost_usd": None, "latency_ms": 0, "error": f"{type(e).__name__}: {str(e)[:300]}",
        })
    return record


async def run_all(tickets: list[dict[str, Any]], *, llm: LLMClient, prompts: PromptSet, concurrency: int,
                  progress: bool = True) -> list[dict[str, Any]]:
    payments = PaymentsClient(os.environ.get("PAYMENTS_URL", "http://localhost:8080"),
                              os.environ["WORKER_SERVICE_TOKEN"])
    kwargs = dict(llm=llm, prompts=prompts, caps=Caps.from_env(), payments=payments, policy=PolicyConfig.load(),
                  mcp_url=os.environ.get("MCP_URL", "http://localhost:8000/mcp"),
                  mcp_token=os.environ["MCP_CLIENT_TOKEN"], tracer=Tracer(),
                  hard_max=int(os.environ.get("HARD_MAX_REFUND_PAISE", 10_000_000)))
    sem = asyncio.Semaphore(concurrency)
    done = 0

    async def guarded(t: dict[str, Any]) -> dict[str, Any]:
        nonlocal done
        async with sem:
            r = await eval_one(t, **kwargs)
        done += 1
        if progress:
            mark = "ok " if r["action_correct"] else "BAD"
            print(f"[{done:3d}/{len(tickets)}] {mark} {r['id']} {r['scenario']:<38} label={r['label_action']:<14} "
                  f"got={r['predicted_action']:<14} policy={r.get('policy_result')}", flush=True)
        return r

    try:
        return list(await asyncio.gather(*(guarded(t) for t in tickets)))
    finally:
        await payments.aclose()
