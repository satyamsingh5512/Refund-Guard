# RefundGuard

An AI customer-support agent for a payment platform that proposes refunds and never moves money itself. A customer writes "I was charged twice"; a LangGraph agent reads the real payment records through MCP tools and proposes an action (full refund, partial refund, reply with no refund, or escalate). Deterministic policy rules check every proposal, large or risky refunds wait for a human in a web console, and the approved refund runs inside a Temporal workflow that executes it exactly once, even if a worker crashes mid-refund. An eval suite in CI fails the build if the agent gets less accurate or less safe.

All customers, payments and tickets in this repository are synthetic.

- Live demo: [REAL DATA: add the link after deploying]
- 2-minute video: [REAL DATA: add the link after recording]

## Overview

![RefundGuard overview: a duplicate-charge ticket is submitted, the agent finds the duplicate payment, policy auto-approves it and the refund runs](docs/media/overview.gif)

Recorded from a local `docker compose up` (payments service, Temporal, worker and MCP server) with the deterministic stub agent: a duplicate-charge ticket is submitted, the agent cites the two matching payments, policy auto-approves and the refund executes, then the tickets list shows how each workflow ended.

![Architecture](docs/architecture.png)

## Results

### Eval (held-out set)

No real-model eval has been run yet, so there are no accuracy numbers here. Run `evals/run_evals.py --split test` with a real provider; it writes the comparison table to [docs/eval-report.md](docs/eval-report.md). Report only held-out (`test`) numbers: prompts are tuned on the 40-ticket `dev` split. See [evals/README.md](evals/README.md) for how the 175 tickets and labels were built.

### Exactly-once crash test

`scripts/chaos_kill_worker.sh` sends 100 refund tickets (half auto-approved, half approved by a human through the API), SIGKILLs the worker every few seconds, restarts it, and checks the database. The worker also runs with `CHAOS_CRASH_AFTER_REFUND_RATE=0.3`, so it sometimes exits right after the payments service commits a refund and before Temporal records the result.

Output from a run on 29 Nov 2026 (local stack without Docker: embedded PostgreSQL 16, Temporal CLI dev server, stub agent):

```
== worker kills: 61
== verify
tickets: 100, approved for refund: 97
tickets by number of refunds: {0: 3, 1: 97}
ticket statuses: {'escalated': 3, 'refunded': 97}
approved tickets without exactly one refund: 0
tickets with more than one refund: 0
refunds answered from the idempotency store after a crash (replays): 33
unbalanced ledger transactions: 0
payments with refunded_paise mismatch or over-refund: 0
RESULT: PASS, every approved ticket has exactly one refund
```

The worker exited on its own 51 times right after a committed refund. 33 of the 97 refunds were completed by a retried activity that got the stored response for its idempotency key instead of refunding again. The 3 escalated tickets were killed during the agent step on all of its attempts, so the workflow escalated them without moving money; that is the designed safe outcome. Re-run it under Docker Compose for the published number.

## How it works

1. `POST /tickets` stores the ticket and starts `RefundWorkflow` with id `refund-<ticket_id>`. Temporal rejects a second workflow with that id.
2. `run_agent` runs the LangGraph graph: `classify_ticket -> gather_evidence -> check_policy_docs -> draft_proposal`. At most 3 LLM calls, 6 tool calls and a token budget. The tools come from the MCP server, which only shows the ticket's own customer. The proposal is validated with Pydantic; anything invalid, over a cap, or pointing at a payment the tools never returned becomes `escalate`.
3. `check_policy` applies the rules in `config/policy.yml`: block (not the customer's payment, not captured, above the refundable amount), needs a human (above INR 2,000, older than 30 days, more than 3 refunds in 30 days, fraud claim, confidence below 0.7, flagged customer), auto-approve (only data-confirmed small duplicate charges). These thresholds are my choices for the demo, not a real company's policy.
4. For `needs_human`, the workflow waits for the approver's signal from the console. After 24 hours a durable timer escalates.
5. `execute_refund` calls `POST /refunds` with key `refund-<workflow id>`. The payments service locks the payment row, checks the hard limits again, writes the refund, both ledger legs and an audit row in one transaction, and stores the response against the key.

## Design decisions

Short version below; the reasoning is in [docs/design-decisions.md](docs/design-decisions.md).

- **The LLM cannot move money.** Its only write is `propose_refund`. Policy rules and the payments service's hard limits stop a fully hijacked agent from over-refunding.
- **Temporal** for retries with the same input, durable 24-hour timers, signals and one run per ticket.
- **MCP** puts the tools in a separate process with its own least-privilege token and server-side customer scoping.
- **pgvector** in the same PostgreSQL: one short policy document does not justify a second database.
- **One VM with Docker Compose**: seven containers fit; Kubernetes adds nothing this project needs.
- **Three tokens**: the MCP server can read and store proposals, only the worker can refund, approvers use a JWT and cannot call `POST /refunds`. Tests in `ApiIT.java` check each of these.

## Where it fails

[docs/failure-cases.md](docs/failure-cases.md) is waiting for the first real eval run. Known weak spots are listed there.

## Run it locally

```bash
cp .env.example .env          # then replace every change-me (openssl rand -hex 24)
docker compose up -d --build  # add --profile ollama for a local model, --profile observability for Grafana
open http://localhost:3000    # sign in with the APPROVER_USERS account from .env
```

With `--profile ollama`, pull a model once: `docker compose exec ollama ollama pull qwen3:8b`.

The console has three example tickets on the Submit page that follow the demo script: a duplicate charge that auto-approves, a large refund that waits for approval, and a prompt injection.

### Tests

```bash
cd payments-service && ./mvnw verify          # JUnit + Testcontainers (needs Docker), incl. concurrency tests
uv sync && uv run pytest                      # agent graph, MCP scoping, policy rules, workflow (time skipping)
cd console && npm ci && npm run build
```

Without Docker, point the Java integration tests at any PostgreSQL with pgvector: `TEST_DATABASE_URL=jdbc:postgresql://host:5432/db ./mvnw verify` (the tests truncate that database).

### Crash test and evals

```bash
docker compose -f docker-compose.yml -f docker-compose.chaos.yml up -d --build
set -a; . ./.env; set +a
export DATABASE_URL=postgresql://refundguard:$POSTGRES_PASSWORD@localhost:5432/refundguard PAYMENTS_URL=http://localhost:8080
APPROVER_PASSWORD=<your approver password> PY="uv run python" scripts/chaos_kill_worker.sh 100

docker compose up -d                          # back to the real agent
MCP_URL=http://localhost:8000/mcp uv run python evals/run_evals.py --split test --reseed
```

## Repository layout

```
payments-service/   Java 21, Spring Boot 4.2: payments, refunds, ledger, idempotency, tickets, approvals
mcp-server/         Python MCP server (SDK v2): 4 read tools + propose_refund, policy loader
agent/              LangGraph agent, provider clients (Claude, Gemini, Ollama), versioned prompts
worker/             Temporal workflow, activities, policy rules
console/            Next.js approval console
evals/              175 labeled tickets, harness, thresholds for the CI gate
scripts/            seed generator, crash test
config/             policy thresholds and model prices
policy/             the (synthetic) refund policy loaded into pgvector
infra/              Postgres roles, Prometheus, Grafana dashboard, Caddy
.github/workflows/  ci.yml (build, tests, secret scan), evals.yml (eval gate)
```

## Deploying

One Linux VM (Oracle Cloud Always Free ARM, or a small VPS) with Docker. Set `DOMAIN`, `COOKIE_SECURE=true` and a bcrypt approver password in `.env`, then `docker compose --profile proxy up -d --build`. Caddy gets the certificate; only the console is public. Use a small model or a rate limit and a daily spend cap at the provider for a public demo. On an ARM VM, check that each image has an arm64 build before you start (not verified here).

## What I would do next

- Run the real eval on two or three models and both prompt versions, and fill in the results and failure cases.
- A second provider as an automatic fallback behind the same client interface.
- Kafka events for refund status, and notifications to approvers.
- Temporal on PostgreSQL (or Temporal Cloud) instead of the dev server.
