#!/usr/bin/env python3
"""Run the RefundGuard eval.

Needs the stack running (Postgres, payments service, MCP server) and these environment variables:
DATABASE_URL (owner role, to insert eval tickets), PAYMENTS_URL, MCP_URL, WORKER_SERVICE_TOKEN,
MCP_CLIENT_TOKEN, plus the LLM settings (LLM_PROVIDER, LLM_MODEL and the provider key).

Examples:
  python evals/run_evals.py --split test                    # held-out set, the numbers you publish
  python evals/run_evals.py --split test --smoke 40 --gate  # the CI gate on pull requests
  python evals/run_evals.py --split dev --prompt-version v2 # tune on dev only
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
from datetime import UTC, datetime
from pathlib import Path

import yaml

from refundguard_agent.llm import make_client
from refundguard_agent.prompts import load_prompts
from refundguard_evals import report
from refundguard_evals.harness import load_tickets, prepare_database, run_all
from refundguard_evals.metrics import gate, summarize

HERE = Path(__file__).resolve().parent


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--split", choices=["dev", "test", "all"], default="test")
    ap.add_argument("--smoke", type=int, help="stratified subset of this many tickets")
    ap.add_argument("--provider", help="override LLM_PROVIDER")
    ap.add_argument("--model", help="override LLM_MODEL")
    ap.add_argument("--prompt-version", help="override PROMPT_VERSION")
    ap.add_argument("--concurrency", type=int, default=4)
    ap.add_argument("--reseed", action="store_true", help="reload seed data first (wipes business data)")
    ap.add_argument("--gate", action="store_true", help="exit 1 if thresholds.yml is not met")
    ap.add_argument("--thresholds", default=str(HERE / "thresholds.yml"))
    ap.add_argument("--no-save", action="store_true", help="do not write results or the report")
    args = ap.parse_args()

    tickets = load_tickets(args.split, args.smoke)
    llm = make_client(args.provider, args.model)
    prompts = load_prompts(args.prompt_version)
    prepare_database(os.environ["DATABASE_URL"], tickets, args.reseed)

    started = datetime.now(UTC)
    print(f"running {len(tickets)} tickets ({args.split}) with {llm.provider}/{llm.model}, prompts {prompts.version}")
    records = asyncio.run(run_all(tickets, llm=llm, prompts=prompts, concurrency=args.concurrency))
    summary = summarize(records)
    thresholds = yaml.safe_load(Path(args.thresholds).read_text())
    failures = gate(summary, thresholds)

    result = {
        "meta": {"started_at": started.isoformat(), "provider": llm.provider, "model": llm.model,
                 "prompt_version": prompts.version, "split": args.split, "smoke": args.smoke,
                 "git_sha": os.environ.get("GITHUB_SHA")},
        "summary": summary, "gate_failures": failures, "records": records,
    }
    print(json.dumps({k: v for k, v in summary.items() if k != "by_group"}, indent=2))
    if not args.no_save:
        name = f"{started.strftime('%Y%m%dT%H%M%S')}_{llm.provider}_{prompts.version}_{args.split}.json"
        out = HERE / "results" / name
        out.parent.mkdir(exist_ok=True)
        out.write_text(json.dumps(result, indent=2, default=str))
        print(f"wrote {out.relative_to(HERE.parent)} and {report.write().relative_to(HERE.parent)}")
    if failures:
        print("EVAL GATE FAILED:\n  " + "\n  ".join(failures), file=sys.stderr)
        return 1 if args.gate else 0
    print("eval gate passed")
    return 0


if __name__ == "__main__":
    sys.exit(main())
