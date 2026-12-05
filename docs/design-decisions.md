# Design decisions

## The LLM proposes, code decides

The agent has no tool that moves money. Its only write tool, `propose_refund`, stores a row in `proposals`. A refund needs three independent things to agree:

1. The deterministic policy rules in `worker/refundguard_worker/policy.py` return `auto_approve`, or return `needs_human` and an approver says yes.
2. The worker calls `POST /refunds` with the worker's service token. No other identity can call that endpoint (`SecurityConfig.java`).
3. The payments service's hard limits pass inside the refund transaction: the payment exists, belongs to the ticket's customer, is captured, and the amount is within the refundable balance and the global cap. A database `CHECK` constraint (`refunds_within_amount`) backs this up.

If a prompt injection fully controls the agent, the worst outcome is a bad proposal. The block rules and the hard limits stop over-refunds, and only small, data-confirmed duplicate charges skip the human.

## Why Temporal instead of a retry loop and a status column

A status column plus a cron retry loop would need hand-written answers to: what if the process dies between the refund call and the status update, how to wait 24 hours for a human without a polling job, how to stop two runs for the same ticket. Temporal gives each of these as a primitive:

- Activity retries with the same input, so the refund call is retried with the same idempotency key.
- `workflow.wait_condition(..., timeout=24h)` is a durable timer that survives restarts. Tests run it in about a second with the time-skipping test server.
- Workflow id `refund-<ticket_id>` with `REJECT_DUPLICATE` means a ticket can only ever start one run.
- Signals deliver the approver's decision to the waiting run.

Workflow code is replayed, so it contains no clock reads, randomness or I/O. LLM calls and HTTP calls are activities.

## What "exactly once" means here, and where it can still break

The refund is at-least-once at the Temporal level (a crashed activity is retried) and at-most-once at the payments level (one refund per idempotency key, enforced by the `idempotency_keys` primary key and `refunds.idempotency_key UNIQUE` in the same transaction). Together that is effectively exactly once for the money movement. `scripts/chaos_kill_worker.sh` tests it.

It can still break if:

- someone calls `POST /refunds` with a different key for the same ticket (only the worker token can, and the worker derives the key from the workflow id);
- the payments database loses committed transactions (backups and replication are out of scope for one VM);
- a real payment gateway sits behind the service and its own idempotency is weaker than ours. Here refunds are recorded, not sent to a bank.

## A retried agent cannot change a decision

`run_agent` may be retried and an LLM may answer differently the second time. `proposals.ticket_id` is `UNIQUE` and the first insert wins; the activity reads the stored proposal back and returns that. The same applies to `decisions.proposal_id`. So the proposal a human approved is the proposal that gets executed.

## Why MCP instead of plain function calling

- The tool boundary is a separate process with its own credentials. The MCP server holds a payments token that can read and store proposals but cannot refund. Plain in-process functions would run with whatever credentials the worker has.
- Scope is enforced server-side. The worker's code (never the model) sets `X-Ticket-Id`; the server resolves it to one customer and rejects any lookup outside it with the same message it uses for a missing record.
- The same tools work from any MCP client, so the eval harness and the worker use the exact same tool layer.

## Why pgvector instead of a separate vector database

The only retrieval is one short policy document. A second database would add a service to run and secure for no gain. pgvector sits in the same PostgreSQL, the MCP server reads it with a read-only role (`policy_reader`), and each chunk records which embedder produced it so query and document vectors always come from the same model. The default embedder is deterministic feature hashing (no model download, works in CI), which behaves like keyword search. Set `EMBEDDER=ollama` for a real embedding model.

## Why the agent graph is small and capped

Four nodes, one LLM call each in three of them, at most 6 tool calls and a token budget. Any cap hit, any invalid JSON, any refund for a payment id the tools never returned becomes `escalate`. A small graph is easy to evaluate, and every failure mode has a defined safe outcome.

## Why one VM with Docker Compose

Seven containers fit on one small VM. Kubernetes would add cost and moving parts without changing anything this project needs to show. The Temporal dev server keeps its state in SQLite on a volume, which is fine for a demo and not for production load: for that, run Temporal with PostgreSQL or use Temporal Cloud.

## Money and the ledger

All amounts are integer paise. Every refund writes two ledger rows (debit `merchant:<id>`, credit `refunds_payable:<customer>`) in the same transaction as the refund. A deferred constraint trigger rejects any transaction whose ledger rows do not balance, and another trigger makes `ledger_entries` and `audit_log` append-only.

## Spring Boot 4 rather than 3

The build plan says Spring Boot 3. When this was built (Nov 2026) Spring Boot 4.2 was the current line and 3.5's open-source support had ended, so the service uses 4.2 (Jackson 3, Spring Security 7, Testcontainers 2). The code targets Java 21.
