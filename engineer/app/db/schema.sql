-- doctask core schema
-- Domain: Immigration Case Intelligence System
-- LangGraph's own checkpointer tables (checkpoints, checkpoint_writes, etc.)
-- are created separately by langgraph-checkpoint-postgres's setup() call.

CREATE EXTENSION IF NOT EXISTS vector;
CREATE EXTENSION IF NOT EXISTS pgcrypto;

-- A "pile" is one client case: a growing collection of related documents.
CREATE TABLE IF NOT EXISTS piles (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    name TEXT NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- Every uploaded/ingested source document.
CREATE TABLE IF NOT EXISTS documents (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    pile_id UUID NOT NULL REFERENCES piles(id) ON DELETE CASCADE,
    filename TEXT NOT NULL,
    doc_type TEXT,                     -- classified type, e.g. 'rfe_response'
    raw_text TEXT NOT NULL,
    content_hash TEXT NOT NULL,        -- for idempotency: skip re-processing identical content
    ingested_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (pile_id, content_hash)
);

-- Chunked + embedded spans of each document, for grounded retrieval + citation.
CREATE TABLE IF NOT EXISTS document_chunks (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    document_id UUID NOT NULL REFERENCES documents(id) ON DELETE CASCADE,
    chunk_index INT NOT NULL,
    char_start INT NOT NULL,
    char_end INT NOT NULL,
    text TEXT NOT NULL,
    embedding vector(1536)
);
CREATE INDEX IF NOT EXISTS document_chunks_embedding_idx
    ON document_chunks USING ivfflat (embedding vector_cosine_ops);

-- Extracted structured facts, each traced back to an exact source span.
CREATE TABLE IF NOT EXISTS facts (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    pile_id UUID NOT NULL REFERENCES piles(id) ON DELETE CASCADE,
    document_id UUID NOT NULL REFERENCES documents(id) ON DELETE CASCADE,
    field_name TEXT NOT NULL,          -- e.g. 'beneficiary_name', 'priority_date'
    field_value TEXT NOT NULL,
    char_start INT,
    char_end INT,
    confidence REAL,
    superseded_by UUID REFERENCES facts(id),  -- set when reconciled/replaced
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- The live, human-approved "Case Register" — one current value per field.
CREATE TABLE IF NOT EXISTS register_entries (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    pile_id UUID NOT NULL REFERENCES piles(id) ON DELETE CASCADE,
    field_name TEXT NOT NULL,
    field_value TEXT NOT NULL,
    source_fact_id UUID NOT NULL REFERENCES facts(id),
    version INT NOT NULL DEFAULT 1,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (pile_id, field_name)
);

-- Conflicts detected during reconciliation, pending human resolution.
CREATE TABLE IF NOT EXISTS conflicts (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    pile_id UUID NOT NULL REFERENCES piles(id) ON DELETE CASCADE,
    field_name TEXT NOT NULL,
    existing_fact_id UUID REFERENCES facts(id),
    incoming_fact_id UUID NOT NULL REFERENCES facts(id),
    status TEXT NOT NULL DEFAULT 'pending', -- pending | approved | rejected
    resolved_at TIMESTAMPTZ,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- Rule-check findings (compliance checklist results), each pointing at a source.
CREATE TABLE IF NOT EXISTS findings (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    pile_id UUID NOT NULL REFERENCES piles(id) ON DELETE CASCADE,
    run_id UUID NOT NULL,
    rule_id TEXT NOT NULL,
    description TEXT NOT NULL,
    severity TEXT NOT NULL DEFAULT 'info', -- info | warning | blocking
    source_document_id UUID REFERENCES documents(id),
    char_start INT,
    char_end INT,
    status TEXT NOT NULL DEFAULT 'pending', -- pending | approved | rejected
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- One row per graph execution (a run over a pile: full or incremental).
CREATE TABLE IF NOT EXISTS runs (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    pile_id UUID NOT NULL REFERENCES piles(id) ON DELETE CASCADE,
    thread_id TEXT NOT NULL,          -- LangGraph checkpointer thread id
    trigger TEXT NOT NULL,            -- 'full_ingest' | 'incremental' | 'rule_check'
    status TEXT NOT NULL DEFAULT 'running', -- running | awaiting_approval | committed | failed
    started_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    finished_at TIMESTAMPTZ,
    cost_usd NUMERIC(10,4) DEFAULT 0,
    input_tokens INT DEFAULT 0,
    output_tokens INT DEFAULT 0
);

-- Per-stage cost/timing breakdown for a run (answers "what did it cost, stage by stage").
CREATE TABLE IF NOT EXISTS run_stages (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    run_id UUID NOT NULL REFERENCES runs(id) ON DELETE CASCADE,
    stage_name TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'pending', -- pending | running | done | retried | skipped | escalated | failed
    started_at TIMESTAMPTZ,
    finished_at TIMESTAMPTZ,
    cost_usd NUMERIC(10,4) DEFAULT 0,
    input_tokens INT DEFAULT 0,
    output_tokens INT DEFAULT 0,
    notes TEXT
);

-- Advisory-lock helper: we use pg_advisory_lock(hashtext(pile_id::text)) at the
-- application layer rather than a table, but we log lock contention here for tests.
CREATE TABLE IF NOT EXISTS lock_events (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    pile_id UUID NOT NULL,
    run_id UUID,
    event TEXT NOT NULL,  -- 'acquired' | 'waited' | 'released'
    at TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- Full audit trail of every register change: what changed, when, and
-- because of which source document. This is what actually answers the
-- brief's "at any moment the system can answer: what changed, when,
-- and because of which source" -- register_entries alone only holds
-- the CURRENT value; this table is the timeline.
CREATE TABLE IF NOT EXISTS register_history (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    pile_id UUID NOT NULL REFERENCES piles(id) ON DELETE CASCADE,
    field_name TEXT NOT NULL,
    old_value TEXT,                    -- NULL for a first-time field
    new_value TEXT NOT NULL,
    source_fact_id UUID NOT NULL REFERENCES facts(id),
    source_document_id UUID NOT NULL REFERENCES documents(id),
    run_id UUID,
    reason TEXT NOT NULL,              -- 'first_value' | 'conflict_approved'
    changed_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS register_history_pile_field_idx
    ON register_history (pile_id, field_name, changed_at);

-- User-uploaded rule checklists, per pile. Closes the cut documented in
-- README ("a single, fixed rule checklist... rather than user-uploaded,
-- per-pile checklists"): check_rules_node itself was always fully real
-- (traceable findings, honest zero-findings, severity levels) -- only
-- the *source* of the ruleset was hardcoded. One row per pile; a fresh
-- upload replaces the active ruleset for that pile (versioned via
-- created_at, not overwritten in place, so a prior ruleset a pile was
-- actually checked against is never lost).
CREATE TABLE IF NOT EXISTS rulesets (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    pile_id UUID NOT NULL REFERENCES piles(id) ON DELETE CASCADE,
    rules JSONB NOT NULL,              -- list of {id, requires_field, description, severity}
    is_active BOOLEAN NOT NULL DEFAULT true,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS rulesets_pile_active_idx
    ON rulesets (pile_id, is_active);

-- Strict human-gate compliance: EVERY register write -- not just
-- conflicting fields -- waits here for approval before it ever touches
-- register_entries. Previously, a first-time (non-conflicting) field
-- auto-committed straight into the register during ingest, which was a
-- documented trade-off but not a strict reading of "before the final
-- output is committed, a person reviews what the system intends to
-- do." This table closes that gap: first-time facts land here as
-- 'pending' and only reach the register via the same approve_or_reject
-- path conflicts already use.
CREATE TABLE IF NOT EXISTS pending_updates (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    pile_id UUID NOT NULL REFERENCES piles(id) ON DELETE CASCADE,
    field_name TEXT NOT NULL,
    incoming_fact_id UUID NOT NULL REFERENCES facts(id),
    run_id UUID,
    status TEXT NOT NULL DEFAULT 'pending', -- pending | approved | rejected
    resolved_at TIMESTAMPTZ,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS pending_updates_pile_status_idx
    ON pending_updates (pile_id, status);

-- Minimal multi-tenant auth: every pile belongs to exactly one API key
-- owner, and every pile-scoped endpoint checks that the caller's key
-- owns the pile before doing anything (see app/api/auth.py). Keys are
-- stored hashed (SHA-256) -- the raw key is shown to the caller exactly
-- once, at creation time, and never persisted or logged in plaintext.
CREATE TABLE IF NOT EXISTS api_keys (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    key_hash TEXT NOT NULL UNIQUE,
    owner_label TEXT NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    revoked_at TIMESTAMPTZ
);

ALTER TABLE piles ADD COLUMN IF NOT EXISTS owner_id UUID REFERENCES api_keys(id);
CREATE INDEX IF NOT EXISTS piles_owner_idx ON piles (owner_id);

-- Token-bucket rate limiting, per API key, stored in Postgres rather
-- than in-process memory -- so limits are enforced consistently even
-- if the API runs as multiple worker processes, and survive a
-- restart mid-window instead of quietly resetting to full capacity.
-- rate_limit_per_minute is both the bucket's refill rate and its max
-- capacity (a simple, easy-to-reason-about choice: "N requests per
-- minute, bursts up to N"). Defaults are generous for a demo/small
-- deployment; see app/api/auth.py for how it's enforced and its
-- documented limitations.
ALTER TABLE api_keys ADD COLUMN IF NOT EXISTS rate_limit_per_minute INTEGER NOT NULL DEFAULT 120;
ALTER TABLE api_keys ADD COLUMN IF NOT EXISTS tokens_remaining DOUBLE PRECISION NOT NULL DEFAULT 120;
ALTER TABLE api_keys ADD COLUMN IF NOT EXISTS last_refill TIMESTAMPTZ NOT NULL DEFAULT now();
