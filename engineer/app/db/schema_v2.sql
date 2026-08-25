-- doctask schema v2 -- Engineering hardening round.
-- Additive only: every statement is IF NOT EXISTS / ADD COLUMN IF NOT EXISTS,
-- safe to run against a database that already has schema.sql applied.
-- Run after schema.sql: psql ... -f app/db/schema.sql -f app/db/schema_v2.sql
-- (bootstrap.sh and Makefile targets are updated to run both.)

-- =========================================================================
-- 13. Production-grade DB constraints/indexes
-- schema.sql had PK/UNIQUE indexes but was missing indexes on the foreign
-- keys applications actually filter/join on -- every one of these backs a
-- real query in repository.py (e.g. "all documents for a pile",
-- "all facts for a document", "all runs for a pile ordered by time").
-- Without them, those queries were sequential scans that just hadn't been
-- felt yet at demo data volumes.
-- =========================================================================
CREATE INDEX IF NOT EXISTS documents_pile_idx ON documents (pile_id);
CREATE INDEX IF NOT EXISTS document_chunks_document_idx ON document_chunks (document_id);
CREATE INDEX IF NOT EXISTS facts_pile_idx ON facts (pile_id);
CREATE INDEX IF NOT EXISTS facts_document_idx ON facts (document_id);
CREATE INDEX IF NOT EXISTS facts_pile_field_idx ON facts (pile_id, field_name);
CREATE INDEX IF NOT EXISTS register_entries_pile_idx ON register_entries (pile_id);
CREATE INDEX IF NOT EXISTS conflicts_pile_status_idx ON conflicts (pile_id, status);
CREATE INDEX IF NOT EXISTS findings_pile_idx ON findings (pile_id);
CREATE INDEX IF NOT EXISTS findings_run_idx ON findings (run_id);
CREATE INDEX IF NOT EXISTS runs_pile_idx ON runs (pile_id, started_at DESC);
CREATE INDEX IF NOT EXISTS run_stages_run_idx ON run_stages (run_id);
-- api_keys is looked up by key_hash on every authenticated request (already
-- UNIQUE, which Postgres backs with an index automatically) -- no change
-- needed there; noted here so this file is a complete accounting of #13.

-- =========================================================================
-- 2. Idempotency keys
-- documents.content_hash already makes *document ingest* idempotent by
-- content. This table extends the same guarantee to arbitrary write
-- endpoints (approve/reject, ruleset upload, batch operations) keyed on a
-- caller-supplied Idempotency-Key header: replaying the same key returns
-- the original response instead of repeating the side effect. Scoped per
-- owner (two tenants can reuse the same key value without colliding) and
-- per endpoint (the same key against two different endpoints is not
-- treated as the same request).
-- =========================================================================
CREATE TABLE IF NOT EXISTS idempotency_keys (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    owner_id UUID REFERENCES api_keys(id),
    idempotency_key TEXT NOT NULL,
    endpoint TEXT NOT NULL,
    request_hash TEXT NOT NULL,        -- sha256 of the request body, to detect key reuse with a *different* body
    status_code INT NOT NULL,
    response_body JSONB NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (owner_id, endpoint, idempotency_key)
);
CREATE INDEX IF NOT EXISTS idempotency_keys_lookup_idx
    ON idempotency_keys (owner_id, endpoint, idempotency_key);

-- =========================================================================
-- 3. Document versioning (beyond content-hash dedup)
-- content_hash already gives byte-identical dedup. This adds an explicit
-- version *chain* for the case where a document is a deliberate amendment
-- of a prior one (e.g. "RFE response v2" superseding "RFE response v1") --
-- content differs, so content_hash alone can't express the relationship.
-- supersedes_document_id is nullable and self-referencing; doc_version is
-- app-assigned (repository.py walks the chain to compute it), defaulting
-- to 1 for a document with no predecessor.
-- =========================================================================
ALTER TABLE documents ADD COLUMN IF NOT EXISTS supersedes_document_id UUID REFERENCES documents(id);
ALTER TABLE documents ADD COLUMN IF NOT EXISTS doc_version INT NOT NULL DEFAULT 1;
CREATE INDEX IF NOT EXISTS documents_supersedes_idx ON documents (supersedes_document_id);

-- =========================================================================
-- 4. OCR detection + fallback
-- file_parsing.py already detects a no-text-layer PDF. This column records
-- which extraction path actually produced a document's raw_text, so the
-- audit trail can show "this document's text came from OCR, at whatever
-- confidence OCR provides" rather than silently looking identical to a
-- normal text-layer extraction.
-- =========================================================================
ALTER TABLE documents ADD COLUMN IF NOT EXISTS text_source TEXT NOT NULL DEFAULT 'native_text';
-- 'native_text' | 'ocr' | 'ocr_unavailable_stub'
ALTER TABLE documents ADD COLUMN IF NOT EXISTS ocr_confidence REAL;

-- =========================================================================
-- 6. Immutable audit-event system
-- register_history already gives an append-only trail for register field
-- changes specifically. This is the general-purpose one: auth events
-- (key created/revoked), approval decisions, and API-level mutations that
-- aren't register writes. Immutability is enforced at the DB layer, not
-- just by application discipline: a trigger rejects any UPDATE or DELETE
-- against this table outright, so a compromised or buggy app process
-- cannot rewrite history even if it tried.
-- =========================================================================
CREATE TABLE IF NOT EXISTS audit_events (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    trace_id UUID,                      -- correlates to the request/job that caused this (see #8)
    owner_id UUID REFERENCES api_keys(id),
    pile_id UUID,
    event_type TEXT NOT NULL,           -- 'api_key_created' | 'api_key_revoked' | 'conflict_resolved' |
                                         -- 'pending_update_resolved' | 'ruleset_uploaded' | 'auth_denied' | ...
    subject_id UUID,                    -- id of the thing acted on (conflict id, key id, etc.)
    detail JSONB NOT NULL DEFAULT '{}'::jsonb,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS audit_events_pile_idx ON audit_events (pile_id, created_at);
CREATE INDEX IF NOT EXISTS audit_events_owner_idx ON audit_events (owner_id, created_at);
CREATE INDEX IF NOT EXISTS audit_events_trace_idx ON audit_events (trace_id);

CREATE OR REPLACE FUNCTION reject_audit_event_mutation() RETURNS TRIGGER AS $$
BEGIN
    RAISE EXCEPTION 'audit_events is append-only: % is not permitted', TG_OP;
END;
$$ LANGUAGE plpgsql;

DROP TRIGGER IF EXISTS audit_events_no_update ON audit_events;
CREATE TRIGGER audit_events_no_update
    BEFORE UPDATE OR DELETE ON audit_events
    FOR EACH ROW EXECUTE FUNCTION reject_audit_event_mutation();

-- =========================================================================
-- 1. Async job/worker architecture
-- A durable, Postgres-backed job queue: API/MCP handlers that used to do
-- the LLM/graph work inline now enqueue a row here and return immediately;
-- a separate worker process (app/worker/run_worker.py) polls this table
-- with SELECT ... FOR UPDATE SKIP LOCKED (safe for multiple concurrent
-- worker processes -- two workers can never grab the same job) and does
-- the actual work. No external broker (Redis/RabbitMQ) needed -- this
-- sandbox's network egress is allowlisted and doesn't include one, and a
-- durable DB-backed queue is a legitimate, common architecture for this
-- job volume; documented as a scaling cut, not a shortcut, in the README.
-- =========================================================================
CREATE TABLE IF NOT EXISTS jobs (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    trace_id UUID NOT NULL,
    job_type TEXT NOT NULL,             -- 'ingest_document' | 'run_rule_check' | ...
    payload JSONB NOT NULL,
    status TEXT NOT NULL DEFAULT 'queued', -- queued | running | done | failed | dead_letter | cancelled
    attempts INT NOT NULL DEFAULT 0,
    max_attempts INT NOT NULL DEFAULT 5,
    next_attempt_at TIMESTAMPTZ NOT NULL DEFAULT now(),  -- backoff: pushed forward on retry, see #10
    last_error TEXT,
    result JSONB,
    owner_id UUID REFERENCES api_keys(id),
    pile_id UUID,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    started_at TIMESTAMPTZ,
    finished_at TIMESTAMPTZ,
    cancel_requested BOOLEAN NOT NULL DEFAULT false  -- #11: cooperative cancellation flag
);
CREATE INDEX IF NOT EXISTS jobs_poll_idx ON jobs (status, next_attempt_at) WHERE status = 'queued';
CREATE INDEX IF NOT EXISTS jobs_pile_idx ON jobs (pile_id);
CREATE INDEX IF NOT EXISTS jobs_trace_idx ON jobs (trace_id);

-- =========================================================================
-- 10. Dead-letter handling
-- A job that exhausts max_attempts moves to jobs.status = 'dead_letter'
-- (see above) AND gets a row here -- a separate table rather than just the
-- status value so dead-lettered jobs are easy to list/alert on without
-- scanning the whole jobs table, and so the "why did we give up" reasoning
-- is captured once, explicitly, rather than inferred from the last error.
-- =========================================================================
CREATE TABLE IF NOT EXISTS dead_letter_jobs (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    job_id UUID NOT NULL REFERENCES jobs(id),
    job_type TEXT NOT NULL,
    payload JSONB NOT NULL,
    attempts INT NOT NULL,
    final_error TEXT NOT NULL,
    dead_lettered_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS dead_letter_jobs_job_idx ON dead_letter_jobs (job_id);
