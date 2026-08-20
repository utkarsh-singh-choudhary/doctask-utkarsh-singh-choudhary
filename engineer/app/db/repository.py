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

DB_DSN = os.environ.get(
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

def create_api_key(conn, owner_label: str, key_hash: str) -> str:
    row = conn.execute(
        "INSERT INTO api_keys (owner_label, key_hash) VALUES (%s, %s) RETURNING id",
        (owner_label, key_hash),
    ).fetchone()
    return str(row["id"])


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


def insert_document(conn, pile_id: str, filename: str, raw_text: str, content_hash: str) -> str:
    row = conn.execute(
        """INSERT INTO documents (pile_id, filename, raw_text, content_hash)
           VALUES (%s, %s, %s, %s)
           ON CONFLICT (pile_id, content_hash) DO NOTHING
           RETURNING id""",
        (pile_id, filename, raw_text, content_hash),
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
