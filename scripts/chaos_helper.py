#!/usr/bin/env python3
"""Helper for chaos_kill_worker.sh: create crash-test fixtures, submit tickets, approve, and verify.

Fixtures are synthetic customers `chs_NNN`, each with a confirmed duplicate charge. Even-numbered ones are
small (auto-approved by policy); odd-numbered ones are above the auto-approve limit, so they wait for a
human, and this helper approves them while the worker is being killed.

Commands: setup N | submit | approve | status | verify
Env: DATABASE_URL, PAYMENTS_URL, APPROVER_USER, APPROVER_PASSWORD
"""
from __future__ import annotations

import json
import os
import sys

import httpx
import psycopg

API = os.environ.get("PAYMENTS_URL", "http://localhost:8080")
DSN = os.environ.get("DATABASE_URL", "postgresql://refundguard:refundguard@localhost:5432/refundguard")
STATE = os.environ.get("CHAOS_STATE", "/tmp/refundguard-chaos.json")
TERMINAL = {"refunded", "rejected", "escalated", "replied", "blocked", "failed"}


def token() -> str:
    r = httpx.post(f"{API}/auth/login", json={"username": os.environ.get("APPROVER_USER", "asha"),
                                               "password": os.environ["APPROVER_PASSWORD"]}, timeout=10)
    r.raise_for_status()
    return r.json()["token"]


def setup(n: int) -> None:
    with psycopg.connect(DSN) as conn:
        conn.execute("DELETE FROM decisions WHERE proposal_id IN (SELECT p.id FROM proposals p JOIN tickets t "
                     "ON t.id = p.ticket_id WHERE t.source = 'chaos')")
        conn.execute("DELETE FROM proposals WHERE ticket_id IN (SELECT id FROM tickets WHERE source = 'chaos')")
        # Refunds and ledger rows from earlier runs stay (append-only ledger); new customers get new ids.
        run = conn.execute("SELECT count(DISTINCT substr(id, 5, 2)) FROM customers WHERE id LIKE 'chs\\_%'").fetchone()[0]
        prefix = f"chs_{run:02d}"
        for i in range(n):
            cid = f"{prefix}{i:03d}"
            amount = 49900 if i % 2 == 0 else 349900
            conn.execute("INSERT INTO customers (id, name, email) VALUES (%s, %s, %s)",
                         (cid, f"Chaos {i}", f"chaos{i}@example.com"))
            for k, offset in ((1, 3600), (2, 3550)):
                pid = f"pay_{cid}_{k}"
                conn.execute(
                    "INSERT INTO payments (id, customer_id, merchant_id, amount_paise, status, captured_at, method, "
                    "items_json) VALUES (%s, %s, 'm_quickbite', %s, 'captured', now() - make_interval(secs => %s), "
                    "'upi', %s::jsonb)",
                    (pid, cid, amount, offset, json.dumps([{"sku": "q-1", "name": "Order", "amount_paise": amount}])))
                conn.execute("INSERT INTO ledger_entries (txn_id, account, debit_paise, credit_paise) VALUES "
                             "(%s, 'gateway_clearing', %s, 0), (%s, 'merchant:m_quickbite', 0, %s)",
                             (f"txn_cap_{pid}", amount, f"txn_cap_{pid}", amount))
    with open(STATE, "w") as f:
        json.dump({"customers": [f"{prefix}{i:03d}" for i in range(n)], "tickets": []}, f)
    print(f"created {n} chaos customers with prefix {prefix}")


def submit() -> None:
    state = json.load(open(STATE))
    jwt = token()
    with httpx.Client(base_url=API, headers={"Authorization": f"Bearer {jwt}"}, timeout=30) as c:
        for cid in state["customers"]:
            r = c.post("/tickets", json={"customer_id": cid, "source": "chaos", "client_ref": f"chaos-{cid}",
                                         "text": "I was charged twice for my QuickBite order, same amount."})
            r.raise_for_status()
            state["tickets"].append(r.json()["ticket"]["id"])
    json.dump(state, open(STATE, "w"))
    print(f"submitted {len(state['tickets'])} tickets")


def approve() -> int:
    state = json.load(open(STATE))
    mine = set(state["tickets"])
    jwt = token()
    n = 0
    with httpx.Client(base_url=API, headers={"Authorization": f"Bearer {jwt}"}, timeout=30) as c:
        for a in c.get("/approvals", params={"status": "pending", "limit": 200}).json():
            if a["ticket_id"] in mine:
                r = c.post(f"/approvals/{a['decision_id']}/decision", json={"approved": True, "note": "chaos test"})
                n += r.status_code == 200
    print(f"approved {n}")
    return n


def statuses() -> dict[str, str]:
    state = json.load(open(STATE))
    with psycopg.connect(DSN) as conn:
        rows = conn.execute("SELECT id, status FROM tickets WHERE id = ANY(%s)", (state["tickets"],)).fetchall()
    return dict(rows)


def status() -> None:
    s = statuses()
    done = sum(v in TERMINAL for v in s.values())
    print(f"{done}/{len(s)} terminal")
    sys.exit(0 if done == len(s) else 3)


def verify() -> None:
    """Pass criteria:
    - no ticket has more than one refund;
    - every ticket whose refund was approved (by policy or by a human) has exactly one refund;
    - tickets that never reached an approval (the agent step ran out of attempts under the kills) have none;
    - the ledger balances and refunded_paise matches the refunds table for every payment.
    """
    state = json.load(open(STATE))
    tickets = state["tickets"]
    with psycopg.connect(DSN) as conn:
        per_ticket = dict(conn.execute(
            "SELECT t.id, count(r.id) FROM tickets t LEFT JOIN refunds r ON r.ticket_id = t.id "
            "WHERE t.id = ANY(%s) GROUP BY t.id", (tickets,)).fetchall())
        approved = {row[0] for row in conn.execute(
            "SELECT p.ticket_id FROM decisions d JOIN proposals p ON p.id = d.proposal_id "
            "WHERE p.ticket_id = ANY(%s) AND (d.policy_result = 'auto_approve' OR d.human_decision = 'approved')",
            (tickets,)).fetchall()}
        unbalanced = conn.execute(
            "SELECT count(*) FROM (SELECT txn_id FROM ledger_entries GROUP BY txn_id "
            "HAVING sum(debit_paise) <> sum(credit_paise)) x").fetchone()[0]
        over = conn.execute(
            "SELECT count(*) FROM payments p WHERE p.refunded_paise > p.amount_paise OR p.refunded_paise <> "
            "(SELECT COALESCE(sum(amount_paise), 0) FROM refunds r WHERE r.payment_id = p.id)").fetchone()[0]
        replays = conn.execute(
            "SELECT count(*) FROM audit_log WHERE action = 'ticket_status' AND entity_id = ANY(%s) "
            "AND details_json->'details'->>'replayed' = 'true'", (tickets,)).fetchone()[0]
    s = statuses()
    counts: dict[int, int] = {}
    for v in per_ticket.values():
        counts[v] = counts.get(v, 0) + 1
    double = [t for t, v in per_ticket.items() if v > 1]
    approved_wrong = [t for t in approved if per_ticket.get(t) != 1]
    unapproved_refunded = [t for t, v in per_ticket.items() if t not in approved and v > 0]
    not_terminal = [t for t, v in s.items() if v not in TERMINAL]
    ok = (bool(tickets) and not double and not approved_wrong and not unapproved_refunded and unbalanced == 0
          and over == 0 and not not_terminal)
    print(f"tickets: {len(tickets)}, approved for refund: {len(approved)}")
    print(f"tickets by number of refunds: {dict(sorted(counts.items()))}")
    print(f"ticket statuses: { {k: list(s.values()).count(k) for k in sorted(set(s.values()))} }")
    print(f"approved tickets without exactly one refund: {len(approved_wrong)}")
    print(f"tickets with more than one refund: {len(double)}")
    print(f"refunds answered from the idempotency store after a crash (replays): {replays}")
    print(f"unbalanced ledger transactions: {unbalanced}")
    print(f"payments with refunded_paise mismatch or over-refund: {over}")
    print("RESULT: PASS, every approved ticket has exactly one refund" if ok else "RESULT: FAIL")
    sys.exit(0 if ok else 1)


if __name__ == "__main__":
    cmd = sys.argv[1] if len(sys.argv) > 1 else ""
    if cmd == "setup":
        setup(int(sys.argv[2]))
    elif cmd == "submit":
        submit()
    elif cmd == "approve":
        approve()
    elif cmd == "status":
        status()
    elif cmd == "verify":
        verify()
    else:
        sys.exit(__doc__)
