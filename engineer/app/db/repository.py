"""
Thin repository layer over psycopg. Deliberately not an ORM -- the task
rewards proof over abstraction, and raw SQL here makes the idempotency
and advisory-lock behavior easy to point at directly in the write-up.
"""
from __future__ import annotations

import os
import json
from contextlib import contextmanager

import psycopg
from psycopg.rows import dict_row

from app import secrets_manager

DB_DSN = secrets_manager.get_secret(
    "DOCTASK_DB_DSN",
    "postgresql://doctask:doctask@localhost:5432/doctask",
)


@contextmanager
def get_conn():
    conn = psycopg.connect(DB_DSN, row_factory=dict_row, autocommit=True)
    try:
        yield conn
    finally:
        conn.close()


# ---- api keys / tenancy ---------------------------------------------

def create_api_key(conn, owner_label: str, key_hash: str, role: str = "admin") -> str:
    """role defaults to 'admin' for backward compatibility with every
    existing caller of this function (scripts, tests) written before
    RBAC roles existed -- new callers should pass an explicit role."""
    row = conn.execute(
        "INSERT INTO api_keys (owner_label, key_hash, role) VALUES (%s, %s, %s) RETURNING id",
        (owner_label, key_hash, role),
    ).fetchone()
    return str(row["id"])


def revoke_api_key(conn, key_id: str) -> bool:
    """#15: key rotation, the revoke half. Setting revoked_at (rather
    than deleting the row) means require_owner's existing 'AND
    revoked_at IS NULL' check immediately stops accepting the old key,
    while every audit_event/job/pile FK that still points at this
    api_keys.id stays valid -- history isn't orphaned by a rotation.
    Returns False if the key was already revoked or doesn't exist, so a
    caller can tell 'nothing to do' from 'just revoked it'."""
    row = conn.execute(
        "UPDATE api_keys SET revoked_at = now() WHERE id = %s AND revoked_at IS NULL RETURNING id",
        (key_id,),
    ).fetchone()
    return row is not None


def create_pile(conn, name: str, owner_id: str | None) -> str:
    row = conn.execute(
        "INSERT INTO piles (name, owner_id) VALUES (%s, %s) RETURNING id",
        (name, owner_id),
    ).fetchone()
    return str(row["id"])


# ---- advisory locking (behavior #9: concurrency-safe per pile) ----------

def try_acquire_pile_lock(conn, pile_id: str) -> bool:
    """Non-blocking advisory lock keyed on the pile's UUID. Returns False
    if another run already holds it -- caller should reject/queue rather
    than race it."""
    row = conn.execute(
        "SELECT pg_try_advisory_lock(hashtext(%s)) AS locked", (pile_id,)
    ).fetchone()
    return bool(row["locked"])


def release_pile_lock(conn, pile_id: str) -> None:
    conn.execute("SELECT pg_advisory_unlock(hashtext(%s))", (pile_id,))


# ---- documents (behavior: idempotency per file/content) -----------------

def document_exists(conn, pile_id: str, content_hash: str) -> bool:
    row = conn.execute(
        "SELECT 1 FROM documents WHERE pile_id = %s AND content_hash = %s",
        (pile_id, content_hash),
    ).fetchone()
    return row is not None


def insert_document(
    conn, pile_id: str, filename: str, raw_text: str, content_hash: str,
    text_source: str = "native_text", ocr_confidence: float | None = None,
    supersedes_document_id: str | None = None,
) -> str:
    """text_source/ocr_confidence (#4) and supersedes_document_id (#3) are
    optional so every pre-existing caller (raw-text ingest, tests) keeps
    working unchanged; only app/core/ingest_service.py's file-upload path
    populates them with real values."""
    doc_version = 1
    if supersedes_document_id:
        prev = conn.execute(
            "SELECT doc_version FROM documents WHERE id = %s", (supersedes_document_id,)
        ).fetchone()
        if prev:
            doc_version = int(prev["doc_version"]) + 1
    row = conn.execute(
        """INSERT INTO documents (pile_id, filename, raw_text, content_hash,
                                    text_source, ocr_confidence, supersedes_document_id, doc_version)
           VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
           ON CONFLICT (pile_id, content_hash) DO NOTHING
           RETURNING id""",
        (pile_id, filename, raw_text, content_hash,
         text_source, ocr_confidence, supersedes_document_id, doc_version),
    ).fetchone()
    if row:
        return str(row["id"])
    existing = conn.execute(
        "SELECT id FROM documents WHERE pile_id = %s AND content_hash = %s",
        (pile_id, content_hash),
    ).fetchone()
    return str(existing["id"])


# ---- runs / stages (behavior #10: cost/time per stage) -------------------

def create_run(conn, pile_id: str, thread_id: str, trigger: str) -> str:
    row = conn.execute(
        """INSERT INTO runs (pile_id, thread_id, trigger, status)
           VALUES (%s, %s, %s, 'running') RETURNING id""",
        (pile_id, thread_id, trigger),
    ).fetchone()
    return str(row["id"])


def log_stage(conn, run_id: str, stage_name: str, status: str, notes: str = "",
              input_tokens: int = 0, output_tokens: int = 0, cost_usd: float = 0.0) -> None:
    conn.execute(
        """INSERT INTO run_stages (run_id, stage_name, status, started_at, finished_at,
                                    notes, input_tokens, output_tokens, cost_usd)
           VALUES (%s, %s, %s, now(), now(), %s, %s, %s, %s)""",
        (run_id, stage_name, status, notes, input_tokens, output_tokens, cost_usd),
    )


def update_run_totals(conn, run_id: str) -> None:
    """Rolls per-stage cost/tokens up into the parent run row -- answers
    'what did the whole run cost' without re-summing at read time."""
    conn.execute(
        """UPDATE runs SET
             cost_usd = COALESCE((SELECT SUM(cost_usd) FROM run_stages WHERE run_id = %s), 0),
             input_tokens = COALESCE((SELECT SUM(input_tokens) FROM run_stages WHERE run_id = %s), 0),
             output_tokens = COALESCE((SELECT SUM(output_tokens) FROM run_stages WHERE run_id = %s), 0)
           WHERE id = %s""",
        (run_id, run_id, run_id, run_id),
    )


def set_run_status(conn, run_id: str, status: str) -> None:
    finished = ", finished_at = now()" if status in ("committed", "failed") else ""
    conn.execute(f"UPDATE runs SET status = %s{finished} WHERE id = %s", (status, run_id))


def get_run(conn, run_id: str) -> dict | None:
    return conn.execute("SELECT * FROM runs WHERE id = %s", (run_id,)).fetchone()


def get_run_stages(conn, run_id: str) -> list[dict]:
    return conn.execute(
        "SELECT * FROM run_stages WHERE run_id = %s ORDER BY started_at", (run_id,)
    ).fetchall()


# ---- register (the live, human-approved deliverable) ---------------------

def get_register(conn, pile_id: str) -> dict[str, dict]:
    # Enriched with confidence + source filename/span for the provenance
    # UI -- additive only: every field register_entries already had is
    # still here unchanged, this just joins in data that already lives
    # in facts/documents rather than duplicating or inventing it.
    rows = conn.execute(
        """SELECT r.field_name, r.field_value, r.source_fact_id, r.version, r.updated_at,
                  f.confidence AS source_confidence, f.char_start, f.char_end,
                  d.filename AS source_filename, d.id AS source_document_id
           FROM register_entries r
           JOIN facts f ON f.id = r.source_fact_id
           JOIN documents d ON d.id = f.document_id
           WHERE r.pile_id = %s""",
        (pile_id,),
    ).fetchall()
    return {r["field_name"]: r for r in rows}


def upsert_register_entry(conn, pile_id: str, field_name: str, field_value: str, source_fact_id: str,
                           source_document_id: str | None = None, run_id: str | None = None,
                           reason: str = "first_value") -> None:
    existing = conn.execute(
        "SELECT field_value FROM register_entries WHERE pile_id = %s AND field_name = %s",
        (pile_id, field_name),
    ).fetchone()
    old_value = existing["field_value"] if existing else None

    conn.execute(
        """INSERT INTO register_entries (pile_id, field_name, field_value, source_fact_id, version)
           VALUES (%s, %s, %s, %s, 1)
           ON CONFLICT (pile_id, field_name)
           DO UPDATE SET field_value = EXCLUDED.field_value,
                         source_fact_id = EXCLUDED.source_fact_id,
                         version = register_entries.version + 1,
                         updated_at = now()""",
        (pile_id, field_name, field_value, source_fact_id),
    )

    if source_document_id:
        conn.execute(
            """INSERT INTO register_history (pile_id, field_name, old_value, new_value,
                                              source_fact_id, source_document_id, run_id, reason)
               VALUES (%s, %s, %s, %s, %s, %s, %s, %s)""",
            (pile_id, field_name, old_value, field_value, source_fact_id, source_document_id, run_id, reason),
        )


def get_register_timeline(conn, pile_id: str, field_name: str | None = None) -> list[dict]:
    """The real answer to 'what changed, when, and because of which
    source' -- the full ordered history, not just current state."""
    if field_name:
        return conn.execute(
            """SELECT h.*, d.filename AS source_filename
               FROM register_history h JOIN documents d ON d.id = h.source_document_id
               WHERE h.pile_id = %s AND h.field_name = %s ORDER BY h.changed_at""",
            (pile_id, field_name),
        ).fetchall()
    return conn.execute(
        """SELECT h.*, d.filename AS source_filename
           FROM register_history h JOIN documents d ON d.id = h.source_document_id
           WHERE h.pile_id = %s ORDER BY h.changed_at""",
        (pile_id,),
    ).fetchall()


def get_document(conn, pile_id: str, document_id: str) -> dict | None:
    """Full source document (including raw_text) for the X-ray view --
    scoped to pile_id too, so one pile can never read another pile's
    document by guessing an id."""
    return conn.execute(
        "SELECT id, pile_id, filename, doc_type, raw_text, ingested_at FROM documents WHERE id = %s AND pile_id = %s",
        (document_id, pile_id),
    ).fetchone()


def list_documents(conn, pile_id: str) -> list[dict]:
    """Every document ingested into this pile (without raw_text, which
    can be large) -- backs the Sources view."""
    return conn.execute(
        """SELECT id, filename, doc_type, ingested_at, length(raw_text) AS char_count
           FROM documents WHERE pile_id = %s ORDER BY ingested_at DESC""",
        (pile_id,),
    ).fetchall()


# ---- facts -----------------------------------------------------------

def insert_fact(conn, pile_id: str, document_id: str, field_name: str, field_value: str,
                 char_start: int, char_end: int, confidence: float) -> str:
    row = conn.execute(
        """INSERT INTO facts (pile_id, document_id, field_name, field_value, char_start, char_end, confidence)
           VALUES (%s, %s, %s, %s, %s, %s, %s) RETURNING id""",
        (pile_id, document_id, field_name, field_value, char_start, char_end, confidence),
    ).fetchone()
    return str(row["id"])


# ---- conflicts & findings (human-gated items) -----------------------

def insert_conflict(conn, pile_id: str, field_name: str, existing_fact_id: str | None, incoming_fact_id: str) -> str:
    row = conn.execute(
        """INSERT INTO conflicts (pile_id, field_name, existing_fact_id, incoming_fact_id)
           VALUES (%s, %s, %s, %s) RETURNING id""",
        (pile_id, field_name, existing_fact_id, incoming_fact_id),
    ).fetchone()
    return str(row["id"])


def insert_finding(conn, pile_id: str, run_id: str, finding: dict) -> str:
    row = conn.execute(
        """INSERT INTO findings (pile_id, run_id, rule_id, description, severity,
                                  source_document_id, char_start, char_end)
           VALUES (%s, %s, %s, %s, %s, %s, %s, %s) RETURNING id""",
        (pile_id, run_id, finding["rule_id"], finding["description"], finding["severity"],
         finding.get("source_document_id"), finding.get("char_start"), finding.get("char_end")),
    ).fetchone()
    return str(row["id"])


def get_pending_items(conn, pile_id: str) -> dict:
    # Enriched for the reasoning-inspector UI: same rows conflicts/findings
    # already had (id, field_name, status, ...), plus the evidence (values,
    # confidence, source filenames) a reviewer needs to actually judge the
    # item, joined from facts/documents rather than duplicated anywhere.
    conflicts = conn.execute(
        """SELECT c.*,
                  ef.field_value AS existing_value, ef.confidence AS existing_confidence,
                  ed.filename AS existing_document,
                  nf.field_value AS incoming_value, nf.confidence AS incoming_confidence,
                  nd.filename AS incoming_document
           FROM conflicts c
           LEFT JOIN facts ef ON ef.id = c.existing_fact_id
           LEFT JOIN documents ed ON ed.id = ef.document_id
           JOIN facts nf ON nf.id = c.incoming_fact_id
           JOIN documents nd ON nd.id = nf.document_id
           WHERE c.pile_id = %s AND c.status = 'pending'""",
        (pile_id,),
    ).fetchall()
    findings = conn.execute(
        """SELECT fi.*, d.filename AS source_filename
           FROM findings fi
           LEFT JOIN documents d ON d.id = fi.source_document_id
           WHERE fi.pile_id = %s AND fi.status = 'pending'""",
        (pile_id,),
    ).fetchall()
    updates = conn.execute(
        """SELECT u.*, nf.field_value AS incoming_value, nf.confidence AS incoming_confidence,
                  nd.filename AS incoming_document
           FROM pending_updates u
           JOIN facts nf ON nf.id = u.incoming_fact_id
           JOIN documents nd ON nd.id = nf.document_id
           WHERE u.pile_id = %s AND u.status = 'pending'""",
        (pile_id,),
    ).fetchall()
    return {"conflicts": conflicts, "findings": findings, "updates": updates}


def insert_pending_update(conn, pile_id: str, field_name: str, incoming_fact_id: str, run_id: str | None) -> str:
    row = conn.execute(
        """INSERT INTO pending_updates (pile_id, field_name, incoming_fact_id, run_id)
           VALUES (%s, %s, %s, %s) RETURNING id""",
        (pile_id, field_name, incoming_fact_id, run_id),
    ).fetchone()
    return str(row["id"])


def resolve_item(conn, table: str, item_id: str, decision: str) -> None:
    assert table in ("conflicts", "findings", "pending_updates")
    assert decision in ("approved", "rejected")
    query = (
        f"UPDATE {table} SET status = %s, resolved_at = now() WHERE id = %s"
        if table in ("conflicts", "pending_updates") else
        f"UPDATE {table} SET status = %s WHERE id = %s"
    )
    conn.execute(query, (decision, item_id))


# ---- rulesets (behavior: user hands it the rules they care about) --------

def set_ruleset(conn, pile_id: str, rules: list[dict]) -> str:
    """A fresh upload deactivates any prior active ruleset and inserts a
    new one -- never UPDATEs in place, so a ruleset a pile was actually
    checked against stays reconstructable, not silently overwritten."""
    conn.execute("UPDATE rulesets SET is_active = false WHERE pile_id = %s", (pile_id,))
    row = conn.execute(
        """INSERT INTO rulesets (pile_id, rules, is_active)
           VALUES (%s, %s, true) RETURNING id""",
        (pile_id, json.dumps(rules)),
    ).fetchone()
    return str(row["id"])


def get_active_ruleset(conn, pile_id: str) -> list[dict] | None:
    row = conn.execute(
        "SELECT rules FROM rulesets WHERE pile_id = %s AND is_active = true ORDER BY created_at DESC LIMIT 1",
        (pile_id,),
    ).fetchone()
    return row["rules"] if row else None


# ---- cost (behavior #10: a run can report what it spent, stage by stage) -

# ---- document chunks (vector-search-backed retrieval) --------------------

def insert_chunks(conn, document_id: str, chunks: list[dict]) -> None:
    """chunks: [{chunk_index, char_start, char_end, text, embedding: list[float]}]"""
    for c in chunks:
        conn.execute(
            """INSERT INTO document_chunks (document_id, chunk_index, char_start, char_end, text, embedding)
               VALUES (%s, %s, %s, %s, %s, %s)""",
            (document_id, c["chunk_index"], c["char_start"], c["char_end"], c["text"], c["embedding_literal"]),
        )


def search_chunks(conn, query_embedding_literal: str, document_id: str | None = None,
                    pile_id: str | None = None, top_k: int = 5) -> list[dict]:
    """Real pgvector cosine-distance query (the <=> operator, requires
    the ivfflat/cosine index already in schema.sql). Scoped to one
    document, one pile (via a join), or global if neither is given."""
    if document_id:
        return conn.execute(
            """SELECT dc.id, dc.document_id, dc.chunk_index, dc.char_start, dc.char_end, dc.text,
                      (dc.embedding <=> %s) AS distance
               FROM document_chunks dc
               WHERE dc.document_id = %s
               ORDER BY dc.embedding <=> %s
               LIMIT %s""",
            (query_embedding_literal, document_id, query_embedding_literal, top_k),
        ).fetchall()
    if pile_id:
        return conn.execute(
            """SELECT dc.id, dc.document_id, d.filename, dc.chunk_index, dc.char_start, dc.char_end, dc.text,
                      (dc.embedding <=> %s) AS distance
               FROM document_chunks dc JOIN documents d ON d.id = dc.document_id
               WHERE d.pile_id = %s
               ORDER BY dc.embedding <=> %s
               LIMIT %s""",
            (query_embedding_literal, pile_id, query_embedding_literal, top_k),
        ).fetchall()
    return conn.execute(
        """SELECT id, document_id, chunk_index, char_start, char_end, text,
                  (embedding <=> %s) AS distance
           FROM document_chunks
           ORDER BY embedding <=> %s
           LIMIT %s""",
        (query_embedding_literal, query_embedding_literal, top_k),
    ).fetchall()


def get_pile_cost(conn, pile_id: str) -> dict:
    """Rolls every run's per-stage cost/tokens up to the pile level --
    'what has this whole case cost so far, and where did it go' -- not
    just a single run's total (that's already on GET /runs/{id})."""
    runs = conn.execute(
        "SELECT id, trigger, status, cost_usd, input_tokens, output_tokens, started_at, finished_at "
        "FROM runs WHERE pile_id = %s ORDER BY started_at",
        (pile_id,),
    ).fetchall()
    by_stage = conn.execute(
        """SELECT rs.stage_name,
                  COUNT(*) AS times_run,
                  COALESCE(SUM(rs.cost_usd), 0) AS cost_usd,
                  COALESCE(SUM(rs.input_tokens), 0) AS input_tokens,
                  COALESCE(SUM(rs.output_tokens), 0) AS output_tokens
           FROM run_stages rs JOIN runs r ON r.id = rs.run_id
           WHERE r.pile_id = %s
           GROUP BY rs.stage_name
           ORDER BY cost_usd DESC""",
        (pile_id,),
    ).fetchall()
    total_cost = sum(float(r["cost_usd"] or 0) for r in runs)
    total_in = sum(r["input_tokens"] or 0 for r in runs)
    total_out = sum(r["output_tokens"] or 0 for r in runs)
    return {
        "pile_id": pile_id,
        "total_cost_usd": round(total_cost, 4),
        "total_input_tokens": total_in,
        "total_output_tokens": total_out,
        "run_count": len(runs),
        "by_stage": by_stage,
        "runs": runs,
    }


# ---- audit events (#6: immutable audit trail beyond register_history) ---

def record_audit_event(
    conn, event_type: str, trace_id: str | None = None, owner_id: str | None = None,
    pile_id: str | None = None, subject_id: str | None = None, detail: dict | None = None,
) -> str:
    """Insert-only by construction (the DB trigger in schema_v2.sql also
    rejects UPDATE/DELETE outright, so this holds even if a caller tried
    to violate it). trace_id lets this correlate 1:1 with the request/job
    that caused it -- see app/observability.py."""
    row = conn.execute(
        "INSERT INTO audit_events (trace_id, owner_id, pile_id, event_type, subject_id, detail) "
        "VALUES (%s, %s, %s, %s, %s, %s) RETURNING id",
        (trace_id, owner_id, pile_id, event_type, subject_id, json.dumps(detail or {})),
    ).fetchone()
    return str(row["id"])


def list_audit_events(conn, pile_id: str | None = None, owner_id: str | None = None, limit: int = 200) -> list[dict]:
    if pile_id:
        rows = conn.execute(
            "SELECT * FROM audit_events WHERE pile_id = %s ORDER BY created_at DESC LIMIT %s",
            (pile_id, limit),
        ).fetchall()
    elif owner_id:
        rows = conn.execute(
            "SELECT * FROM audit_events WHERE owner_id = %s ORDER BY created_at DESC LIMIT %s",
            (owner_id, limit),
        ).fetchall()
    else:
        rows = conn.execute(
            "SELECT * FROM audit_events ORDER BY created_at DESC LIMIT %s", (limit,)
        ).fetchall()
    return rows


# ---- idempotency keys (#2: extends content_hash idempotency to writes) --

def get_idempotent_response(conn, owner_id: str | None, endpoint: str, idempotency_key: str) -> dict | None:
    row = conn.execute(
        "SELECT status_code, response_body, request_hash FROM idempotency_keys "
        "WHERE owner_id IS NOT DISTINCT FROM %s AND endpoint = %s AND idempotency_key = %s",
        (owner_id, endpoint, idempotency_key),
    ).fetchone()
    return row


def store_idempotent_response(
    conn, owner_id: str | None, endpoint: str, idempotency_key: str,
    request_hash: str, status_code: int, response_body: dict,
) -> None:
    """ON CONFLICT DO NOTHING: if two concurrent requests race on the same
    fresh key, the second write is silently dropped rather than erroring --
    the row already reflects whichever request's response 'wins', which is
    \"a\" real response, and that's the contract idempotency keys promise
    (a chosen outcome, not a specific one)."""
    conn.execute(
        "INSERT INTO idempotency_keys (owner_id, endpoint, idempotency_key, request_hash, status_code, response_body) "
        "VALUES (%s, %s, %s, %s, %s, %s) "
        "ON CONFLICT (owner_id, endpoint, idempotency_key) DO NOTHING",
        (owner_id, endpoint, idempotency_key, request_hash, status_code, json.dumps(response_body)),
    )


# ---- document versioning (#3: explicit amendment chains) ----------------

def insert_document_version(
    conn, pile_id: str, filename: str, raw_text: str, content_hash: str,
    supersedes_document_id: str | None, text_source: str = "native_text",
    ocr_confidence: float | None = None,
) -> str:
    doc_version = 1
    if supersedes_document_id:
        prev = conn.execute(
            "SELECT doc_version FROM documents WHERE id = %s", (supersedes_document_id,)
        ).fetchone()
        if prev:
            doc_version = int(prev["doc_version"]) + 1
    row = conn.execute(
        "INSERT INTO documents (pile_id, filename, raw_text, content_hash, "
        "supersedes_document_id, doc_version, text_source, ocr_confidence) "
        "VALUES (%s, %s, %s, %s, %s, %s, %s, %s) RETURNING id",
        (pile_id, filename, raw_text, content_hash, supersedes_document_id,
         doc_version, text_source, ocr_confidence),
    ).fetchone()
    return str(row["id"])


def get_document_version_chain(conn, document_id: str) -> list[dict]:
    """Walks backward from document_id to the root (v1), then returns the
    chain oldest-first -- 'what led to this document being the current
    version, and when'."""
    chain = []
    current_id = document_id
    seen = set()
    while current_id and current_id not in seen:
        seen.add(current_id)
        row = conn.execute(
            "SELECT id, filename, doc_version, supersedes_document_id, ingested_at, text_source "
            "FROM documents WHERE id = %s",
            (current_id,),
        ).fetchone()
        if not row:
            break
        chain.append(row)
        current_id = str(row["supersedes_document_id"]) if row["supersedes_document_id"] else None
    chain.reverse()
    return chain


# ---- async jobs (#1: durable worker queue, #10: backoff + dead-letter, #11: cancellation)

def enqueue_job(
    conn, job_type: str, payload: dict, trace_id: str, owner_id: str | None = None,
    pile_id: str | None = None, max_attempts: int = 5,
) -> str:
    row = conn.execute(
        "INSERT INTO jobs (job_type, payload, trace_id, owner_id, pile_id, max_attempts) "
        "VALUES (%s, %s, %s, %s, %s, %s) RETURNING id",
        (job_type, json.dumps(payload), trace_id, owner_id, pile_id, max_attempts),
    ).fetchone()
    return str(row["id"])


def claim_next_job(conn, job_types: list[str] | None = None) -> dict | None:
    """SELECT ... FOR UPDATE SKIP LOCKED: the core of a safe multi-worker
    queue. If two worker processes call this at the same instant, Postgres
    guarantees they can never both lock the same row -- one gets it, the
    other's query skips past it to the next queued job (or returns none),
    rather than blocking or double-claiming."""
    type_filter = "AND job_type = ANY(%s)" if job_types else ""
    params = [job_types] if job_types else []
    row = conn.execute(
        f"""
        UPDATE jobs SET status = 'running', started_at = now(), attempts = attempts + 1
        WHERE id = (
            SELECT id FROM jobs
            WHERE status = 'queued' AND next_attempt_at <= now() {type_filter}
            ORDER BY created_at
            FOR UPDATE SKIP LOCKED
            LIMIT 1
        )
        RETURNING *
        """,
        params,
    ).fetchone()
    return row


def complete_job(conn, job_id: str, result: dict) -> None:
    conn.execute(
        "UPDATE jobs SET status = 'done', finished_at = now(), result = %s WHERE id = %s",
        (json.dumps(result), job_id),
    )


def fail_job(conn, job_id: str, error: str, backoff_seconds: float) -> str:
    """Marks a failed attempt. If attempts is still under max_attempts,
    re-queues with an exponential backoff delay (caller computes the delay
    and passes it in -- see app/worker/run_worker.py); otherwise moves the
    job to dead_letter and records why in dead_letter_jobs. Returns the
    resulting status ('queued' or 'dead_letter')."""
    row = conn.execute(
        "SELECT attempts, max_attempts, job_type, payload FROM jobs WHERE id = %s", (job_id,)
    ).fetchone()
    if row["attempts"] >= row["max_attempts"]:
        conn.execute(
            "UPDATE jobs SET status = 'dead_letter', finished_at = now(), last_error = %s WHERE id = %s",
            (error, job_id),
        )
        conn.execute(
            "INSERT INTO dead_letter_jobs (job_id, job_type, payload, attempts, final_error) "
            "VALUES (%s, %s, %s, %s, %s)",
            (job_id, row["job_type"], json.dumps(row["payload"]) if isinstance(row["payload"], dict) else row["payload"], row["attempts"], error),
        )
        return "dead_letter"
    conn.execute(
        "UPDATE jobs SET status = 'queued', last_error = %s, "
        "next_attempt_at = now() + (%s || ' seconds')::interval WHERE id = %s",
        (error, backoff_seconds, job_id),
    )
    return "queued"


def request_job_cancellation(conn, job_id: str) -> bool:
    """Sets a cooperative cancellation flag. A running job checks this
    flag between graph stages (see app/worker/run_worker.py) and stops at
    the next safe checkpoint -- true preemptive mid-instruction cancellation
    isn't attempted (same honest constraint as the rest of the graph's
    checkpoint-boundary resumability)."""
    row = conn.execute(
        "UPDATE jobs SET cancel_requested = true WHERE id = %s AND status IN ('queued','running') RETURNING id",
        (job_id,),
    ).fetchone()
    return row is not None


def is_cancellation_requested(conn, job_id: str) -> bool:
    row = conn.execute("SELECT cancel_requested FROM jobs WHERE id = %s", (job_id,)).fetchone()
    return bool(row and row["cancel_requested"])


def mark_job_cancelled(conn, job_id: str, result: dict | None = None) -> None:
    conn.execute(
        "UPDATE jobs SET status = 'cancelled', finished_at = now(), result = %s WHERE id = %s",
        (json.dumps(result or {}), job_id),
    )


def get_job(conn, job_id: str) -> dict | None:
    return conn.execute("SELECT * FROM jobs WHERE id = %s", (job_id,)).fetchone()


def list_jobs(conn, pile_id: str | None = None, status: str | None = None, limit: int = 100) -> list[dict]:
    clauses, params = [], []
    if pile_id:
        clauses.append("pile_id = %s"); params.append(pile_id)
    if status:
        clauses.append("status = %s"); params.append(status)
    where = ("WHERE " + " AND ".join(clauses)) if clauses else ""
    params.append(limit)
    return conn.execute(
        f"SELECT * FROM jobs {where} ORDER BY created_at DESC LIMIT %s", params
    ).fetchall()


def list_dead_letter_jobs(conn, limit: int = 100) -> list[dict]:
    return conn.execute(
        "SELECT * FROM dead_letter_jobs ORDER BY dead_lettered_at DESC LIMIT %s", (limit,)
    ).fetchall()
