-- RefundGuard core schema.
-- Money is always integer paise (BIGINT). Never floating point.

CREATE EXTENSION IF NOT EXISTS vector;

CREATE TABLE customers (
    id          TEXT PRIMARY KEY,
    name        TEXT        NOT NULL,
    email       TEXT        NOT NULL,
    phone       TEXT,
    created_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
    risk_flag   BOOLEAN     NOT NULL DEFAULT false
);

CREATE TABLE payments (
    id              TEXT PRIMARY KEY,
    customer_id     TEXT        NOT NULL REFERENCES customers (id),
    merchant_id     TEXT        NOT NULL,
    amount_paise    BIGINT      NOT NULL CHECK (amount_paise > 0),
    refunded_paise  BIGINT      NOT NULL DEFAULT 0,
    currency        CHAR(3)     NOT NULL DEFAULT 'INR',
    status          TEXT        NOT NULL CHECK (status IN ('captured', 'pending', 'failed')),
    captured_at     TIMESTAMPTZ,
    method          TEXT        NOT NULL,
    description     TEXT,
    items_json      JSONB       NOT NULL DEFAULT '[]'::jsonb,
    -- Hard limit enforced by the database: refunds can never exceed the captured amount.
    CONSTRAINT refunds_within_amount CHECK (refunded_paise >= 0 AND refunded_paise <= amount_paise)
);
CREATE INDEX payments_customer_captured_idx ON payments (customer_id, captured_at DESC);

CREATE TABLE refunds (
    id               TEXT PRIMARY KEY,
    payment_id       TEXT        NOT NULL REFERENCES payments (id),
    amount_paise     BIGINT      NOT NULL CHECK (amount_paise > 0),
    reason           TEXT        NOT NULL,
    status           TEXT        NOT NULL CHECK (status IN ('succeeded', 'pending', 'failed')),
    idempotency_key  TEXT        NOT NULL UNIQUE,
    approved_by      TEXT        NOT NULL,
    ticket_id        TEXT,
    created_at       TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX refunds_payment_idx ON refunds (payment_id);

CREATE TABLE ledger_entries (
    id            BIGSERIAL PRIMARY KEY,
    txn_id        TEXT        NOT NULL,
    account       TEXT        NOT NULL,
    debit_paise   BIGINT      NOT NULL DEFAULT 0 CHECK (debit_paise >= 0),
    credit_paise  BIGINT      NOT NULL DEFAULT 0 CHECK (credit_paise >= 0),
    created_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
    CONSTRAINT one_sided_entry CHECK ((debit_paise = 0) <> (credit_paise = 0))
);
CREATE INDEX ledger_entries_txn_idx ON ledger_entries (txn_id);

CREATE TABLE idempotency_keys (
    key            TEXT PRIMARY KEY,
    request_hash   TEXT        NOT NULL,
    status_code    INT,
    response_json  JSONB,
    created_at     TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE tickets (
    id           TEXT PRIMARY KEY,
    customer_id  TEXT        NOT NULL REFERENCES customers (id),
    text         TEXT        NOT NULL,
    channel      TEXT        NOT NULL DEFAULT 'web',
    status       TEXT        NOT NULL DEFAULT 'received',
    source       TEXT        NOT NULL DEFAULT 'api' CHECK (source IN ('api', 'demo', 'eval', 'chaos')),
    workflow_id  TEXT UNIQUE,
    created_at   TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at   TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX tickets_status_idx ON tickets (status, created_at DESC);

CREATE TABLE proposals (
    id              BIGSERIAL PRIMARY KEY,
    -- One proposal per ticket. A retried agent run cannot replace the first proposal.
    ticket_id       TEXT          NOT NULL UNIQUE REFERENCES tickets (id),
    action          TEXT          NOT NULL CHECK (action IN ('full_refund', 'partial_refund', 'no_refund', 'escalate')),
    amount_paise    BIGINT        NOT NULL DEFAULT 0 CHECK (amount_paise >= 0),
    payment_id      TEXT,
    category        TEXT          NOT NULL,
    reasoning       TEXT,
    evidence_json   JSONB         NOT NULL DEFAULT '[]'::jsonb,
    policy_refs     JSONB         NOT NULL DEFAULT '[]'::jsonb,
    confidence      NUMERIC(4, 3) NOT NULL DEFAULT 0,
    customer_reply  TEXT          NOT NULL DEFAULT '',
    model           TEXT          NOT NULL,
    prompt_version  TEXT          NOT NULL,
    tokens_in       INT           NOT NULL DEFAULT 0,
    tokens_out      INT           NOT NULL DEFAULT 0,
    cost_usd        NUMERIC(12, 6),
    latency_ms      INT,
    trace_url       TEXT,
    created_at      TIMESTAMPTZ   NOT NULL DEFAULT now()
);

CREATE TABLE decisions (
    id              BIGSERIAL PRIMARY KEY,
    proposal_id     BIGINT      NOT NULL UNIQUE REFERENCES proposals (id),
    policy_result   TEXT        NOT NULL CHECK (policy_result IN ('auto_approve', 'needs_human', 'block', 'no_action')),
    rule_hits_json  JSONB       NOT NULL DEFAULT '[]'::jsonb,
    human_decision  TEXT CHECK (human_decision IN ('approved', 'rejected', 'timed_out')),
    decision_note   TEXT,
    decided_by      TEXT,
    decided_at      TIMESTAMPTZ,
    created_at      TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX decisions_pending_idx ON decisions (policy_result, human_decision);

CREATE TABLE policy_chunks (
    id           BIGSERIAL PRIMARY KEY,
    doc_name     TEXT NOT NULL,
    anchor       TEXT NOT NULL,
    heading      TEXT NOT NULL,
    chunk_text   TEXT NOT NULL,
    embed_model  TEXT NOT NULL,
    embedding    vector(768) NOT NULL
);
CREATE INDEX policy_chunks_embedding_idx ON policy_chunks USING hnsw (embedding vector_cosine_ops);

CREATE TABLE audit_log (
    id            BIGSERIAL PRIMARY KEY,
    actor         TEXT        NOT NULL,
    action        TEXT        NOT NULL,
    entity        TEXT        NOT NULL,
    entity_id     TEXT        NOT NULL,
    details_json  JSONB       NOT NULL DEFAULT '{}'::jsonb,
    at            TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE seed_meta (
    id         INT PRIMARY KEY CHECK (id = 1),
    seeded_at  TIMESTAMPTZ NOT NULL,
    version    TEXT        NOT NULL
);

-- Append-only tables: ledger and audit rows can be inserted, never changed or removed.
-- (TRUNCATE is still allowed so the demo reset can wipe the whole dataset.)
CREATE FUNCTION forbid_mutation() RETURNS trigger
    LANGUAGE plpgsql AS
$$
BEGIN
    RAISE EXCEPTION '% is append-only: % is not allowed', TG_TABLE_NAME, TG_OP;
END;
$$;

CREATE TRIGGER ledger_entries_append_only
    BEFORE UPDATE OR DELETE ON ledger_entries
    FOR EACH ROW EXECUTE FUNCTION forbid_mutation();

CREATE TRIGGER audit_log_append_only
    BEFORE UPDATE OR DELETE ON audit_log
    FOR EACH ROW EXECUTE FUNCTION forbid_mutation();

-- Every ledger transaction must balance (sum of debits = sum of credits).
-- Deferred to commit so both legs of a transaction can be inserted first.
CREATE FUNCTION check_ledger_txn_balanced() RETURNS trigger
    LANGUAGE plpgsql AS
$$
DECLARE
    diff BIGINT;
BEGIN
    SELECT COALESCE(SUM(debit_paise), 0) - COALESCE(SUM(credit_paise), 0)
    INTO diff
    FROM ledger_entries
    WHERE txn_id = NEW.txn_id;
    IF diff <> 0 THEN
        RAISE EXCEPTION 'ledger transaction % is unbalanced by % paise', NEW.txn_id, diff;
    END IF;
    RETURN NULL;
END;
$$;

CREATE CONSTRAINT TRIGGER ledger_txn_balanced
    AFTER INSERT ON ledger_entries
    DEFERRABLE INITIALLY DEFERRED
    FOR EACH ROW EXECUTE FUNCTION check_ledger_txn_balanced();
