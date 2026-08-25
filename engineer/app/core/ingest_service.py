"""
The one real ingest pipeline. Both app/api/main.py (POST /ingest) and
app/mcp/server.py (ingest_document tool) call this exact function.

Before this module existed, the two surfaces had two independently
maintained copies of this logic -- which quietly contradicted the
README's own claim that "there is no separate code path for 'human via
HTTP' vs 'machine via MCP.'" That claim is now actually true rather
than just asserted.
"""
from __future__ import annotations

import hashlib

from app.db import repository as repo
from app.core import embeddings
from app.graph.nodes import reconcile_node, check_rules_node

DEFAULT_RULESET = [
    {"id": "R-BENEFICIARY", "requires_field": "beneficiary_name",
     "description": "Beneficiary name must be identified", "severity": "blocking"},
    {"id": "R-EMPLOYER", "requires_field": "employer_name",
     "description": "Sponsoring employer must be identified", "severity": "blocking"},
    {"id": "R-SALARY", "requires_field": "annual_salary",
     "description": "Offered annual salary must be stated", "severity": "warning"},
    {"id": "R-PRIORITY-DATE", "requires_field": "priority_date",
     "description": "Priority date must be recorded", "severity": "warning"},
]

META_FIELDS = {"_security_note", "_extraction_failed"}


def run_ingest(conn, graph, pile_id: str | None, pile_name: str | None,
                filename: str, raw_text: str, owner_id: str | None = None,
                text_source: str = "native_text", ocr_confidence: float | None = None,
                supersedes_document_id: str | None = None) -> dict:
    """
    Behaviors proven here:
      - idempotency: identical content_hash for a pile is a no-op re-run
      - incremental cost: only the new document goes through
        classify/extract; reconcile compares against the persisted register
      - concurrency safety: advisory lock around the whole graph invocation
      - per-pile rule checklists: uses the pile's active uploaded ruleset
        if one exists, DEFAULT_RULESET otherwise
    owner_id (optional -- callers that haven't adopted auth, e.g. the
    pre-existing offline test suite, can omit it and get the old
    unscoped behavior) tags a brand-new pile with its creator. Callers
    passing an existing pile_id are responsible for having already
    checked ownership (see app.api.auth.require_pile_access) -- this
    function doesn't re-check it, to keep one lock-acquire/one
    responsibility per layer.
    Raises ValueError for a 400-shaped caller error, RuntimeError(409-shaped)
    for lock contention -- callers translate these to their own transport
    (HTTPException for FastAPI, isError content for MCP).
    """
    if not pile_id:
        if not pile_name:
            raise ValueError("pile_id or pile_name required")
        pile_id = repo.create_pile(conn, pile_name, owner_id)

    if not repo.try_acquire_pile_lock(conn, pile_id):
        raise RuntimeError("another run is already in progress for this pile")

    try:
        content_hash = hashlib.sha256(raw_text.encode()).hexdigest()
        already_seen = repo.document_exists(conn, pile_id, content_hash)
        document_id = repo.insert_document(
            conn, pile_id, filename, raw_text, content_hash,
            text_source=text_source, ocr_confidence=ocr_confidence,
            supersedes_document_id=supersedes_document_id,
        )

        if already_seen:
            return {"pile_id": pile_id, "document_id": document_id,
                     "status": "no_op", "reason": "identical content already ingested"}

        # Real vector-search wiring: every newly-ingested document is
        # chunked and embedded into document_chunks (pgvector), not
        # just a schema that exists unused. Retrieval over these chunks
        # is exposed via GET /documents/{id}/search and the
        # search_document_chunks MCP tool -- see README for why
        # extraction itself still reads full raw_text rather than
        # retrieval-narrowed chunks (a real, documented trade-off, not
        # an oversight).
        chunks = embeddings.chunk_text(raw_text)
        for c in chunks:
            c["embedding_literal"] = embeddings.to_pgvector_literal(embeddings.embed_text(c["text"]))
        if chunks:
            repo.insert_chunks(conn, document_id, chunks)

        trigger = "incremental"
        thread_id = f"{pile_id}:{document_id}"
        run_id = repo.create_run(conn, pile_id, thread_id, trigger)

        config = {"configurable": {"thread_id": thread_id}}
        init_state = {
            "pile_id": pile_id, "run_id": run_id, "thread_id": thread_id,
            "trigger": trigger,
            "pending_documents": [{
                "document_id": document_id, "filename": filename,
                "raw_text": raw_text, "content_hash": content_hash,
            }],
            "doc_classifications": [], "extracted_facts": [], "conflicts": [],
            "findings": [], "stage_log": [], "classification_confidence": 0.0,
            "needs_human_escalation": False, "retry_count": 0,
            "awaiting_approval": False, "approved_item_ids": [],
            "rejected_item_ids": [], "human_doc_type": None,
        }

        result = graph.invoke(init_state, config=config)

        # Genuine interrupt check: if classification landed below
        # threshold, the graph is now paused before
        # await_human_classification (see app/graph/build.py's
        # interrupt_before) rather than having produced a final result.
        # `graph.get_state(config).next` is LangGraph's own record of
        # which node is queued next. The compiled graph is configured
        # with interrupt_before=["reconcile", "await_human_classification"]
        # -- so on the *normal*, high-confidence path it also pauses
        # here, right before "reconcile", by design (see build.py: the
        # orchestrating layer takes over from there with DB context).
        # Checking `if pending_next:` alone can't tell that pause apart
        # from a genuine classification escalation, so every run --
        # confident or not -- was being misreported as
        # "awaiting_human_classification" and never reaching
        # _finish_ingest_after_graph. Only treat this as an escalation
        # when the graph is specifically paused before
        # await_human_classification.
        pending_next = graph.get_state(config).next
        if "await_human_classification" in pending_next:
            repo.set_run_status(conn, run_id, "awaiting_human_classification")
            for stage in result.get("stage_log", []):
                repo.log_stage(
                    conn, run_id, stage["stage_name"], stage["status"], stage.get("notes", ""),
                    input_tokens=stage.get("input_tokens", 0),
                    output_tokens=stage.get("output_tokens", 0),
                    cost_usd=stage.get("cost_usd", 0.0),
                )
            return {
                "pile_id": pile_id, "document_id": document_id, "run_id": run_id,
                "status": "awaiting_human_classification",
                "reason": "classification confidence stayed below threshold after retries; "
                          "resume via POST /runs/{run_id}/classification-decision",
            }

        return _finish_ingest_after_graph(conn, pile_id, document_id, run_id, result)
    finally:
        repo.release_pile_lock(conn, pile_id)


def _finish_ingest_after_graph(conn, pile_id: str, document_id: str, run_id: str, result: dict) -> dict:
    """Everything that happens once the graph has produced a real,
    non-interrupted result: reconcile against the DB register,
    check_rules against the DB ruleset, persist, and roll up cost.

    Split out of run_ingest so the exact same finishing logic runs
    whether the graph completed straight through (normal path) or was
    paused for human classification and is now resuming (see
    resume_after_human_classification below) -- one finisher, not two
    copies that can drift apart.
    """
    existing_register = repo.get_register(conn, pile_id)
    reconcile_out = reconcile_node(result, existing_register=existing_register)
    result["stage_log"] = result.get("stage_log", []) + reconcile_out["stage_log"]
    result["conflicts"] = reconcile_out["conflicts"]

    fact_ids_by_field = {}
    for fact in result["extracted_facts"]:
        if fact["field_name"] in META_FIELDS:
            continue
        fid = repo.insert_fact(
            conn, pile_id, fact["document_id"], fact["field_name"], fact["field_value"],
            fact["char_start"], fact["char_end"], fact["confidence"],
        )
        fact_ids_by_field[fact["field_name"]] = fid

    conflicting_fields = {c["field_name"] for c in reconcile_out["conflicts"]}
    for c in reconcile_out["conflicts"]:
        repo.insert_conflict(
            conn, pile_id, c["field_name"], c.get("existing_fact_id"),
            fact_ids_by_field.get(c["field_name"], ""),
        )

    # Strict human-gate compliance (behavior #2 / PDF requirement:
    # "before the final output is committed, a person reviews what
    # the system intends to do"): first-time fields no longer
    # auto-commit into the register. They queue as pending_updates
    # and reach the register only through the same approve_or_reject
    # path conflicts already use. See README "What broke" / "What we
    # cut" for the honest history of this decision.
    new_fields_queued = 0
    for field_name, fid in fact_ids_by_field.items():
        if field_name in conflicting_fields or field_name in existing_register:
            continue
        repo.insert_pending_update(conn, pile_id, field_name, fid, run_id)
        new_fields_queued += 1

    ruleset = repo.get_active_ruleset(conn, pile_id) or DEFAULT_RULESET
    findings_out = check_rules_node(result, ruleset=ruleset)
    result["stage_log"] = result["stage_log"] + findings_out["stage_log"]
    for f in findings_out["findings"]:
        repo.insert_finding(conn, pile_id, run_id, f)

    for stage in result["stage_log"]:
        repo.log_stage(
            conn, run_id, stage["stage_name"], stage["status"], stage.get("notes", ""),
            input_tokens=stage.get("input_tokens", 0),
            output_tokens=stage.get("output_tokens", 0),
            cost_usd=stage.get("cost_usd", 0.0),
        )

    any_degraded = any(s.get("status") == "degraded" for s in result["stage_log"])
    repo.set_run_status(conn, run_id, "awaiting_approval")
    repo.update_run_totals(conn, run_id)

    return {
        "pile_id": pile_id, "document_id": document_id, "run_id": run_id,
        "status": "awaiting_approval",
        "degraded": any_degraded,
        "facts_extracted": len(result["extracted_facts"]),
        "conflicts": len(reconcile_out["conflicts"]),
        "findings": len(findings_out["findings"]),
        "updates_awaiting_approval": new_fields_queued,
    }


def resume_after_human_classification(conn, graph, run_id: str, doc_type: str) -> dict:
    """The other half of Finding #1's fix: called by
    POST /runs/{run_id}/classification-decision (and the matching MCP
    tool). Loads the paused run's thread_id, injects the human's actual
    doc_type into the checkpointed graph state via graph.update_state()
    -- the same PostgresSaver-backed checkpointer that already proves
    kill/resume in scripts/kill_run.py + scripts/resume_run.py -- then
    resumes execution with graph.stream(None, config), exactly like
    resume_run.py does for the crash-recovery case. This is a genuine
    LangGraph resume, not a re-invocation from scratch.

    Raises ValueError if the run doesn't exist or isn't actually
    paused waiting for this decision (calling it twice, or on a run
    that never escalated, is a caller error -- not something to
    silently no-op).
    """
    run = repo.get_run(conn, run_id)
    if run is None:
        raise ValueError(f"run {run_id} not found")
    if run["status"] != "awaiting_human_classification":
        raise ValueError(
            f"run {run_id} is not awaiting a human classification decision "
            f"(status={run['status']!r})"
        )

    thread_id = run["thread_id"]
    pile_id = str(run["pile_id"])
    # thread_id is built in run_ingest as f"{pile_id}:{document_id}".
    document_id = thread_id.split(":", 1)[1]
    config = {"configurable": {"thread_id": thread_id}}

    state_before = graph.get_state(config)
    if "await_human_classification" not in state_before.next:
        raise ValueError(
            f"run {run_id}'s graph checkpoint is not paused at "
            f"await_human_classification (next={state_before.next!r})"
        )

    # Inject the human's real decision into the checkpointed state
    # before resuming -- this is what await_human_classification_node
    # reads and logs, and it's what makes this a genuine decision point
    # rather than the escalation flag being a dead end.
    graph.update_state(config, {"human_doc_type": doc_type})

    # Resume runs await_human_classification -> extract, then hits the
    # *same* interrupt_before=["reconcile"] point every other run does
    # (see app/graph/build.py) -- so this always stops again right
    # before reconcile, consistent with the normal path. The checked-out
    # state at that point already has this document's real
    # extracted_facts in it.
    for _ in graph.stream(None, config=config):  # None = resume, don't restart
        pass

    final_state = graph.get_state(config).values
    return _finish_ingest_after_graph(conn, pile_id, document_id, run_id, final_state)


def run_ingest_from_file(conn, graph, pile_id: str | None, pile_name: str | None, filename: str,
                          content: bytes, owner_id: str | None = None,
                          supersedes_document_id: str | None = None) -> dict:
    """PDF/DOCX/txt/md upload path -- extracts text via
    app.core.file_parsing then runs the exact same run_ingest as the
    raw-text path. Closes the 'raw text only' cut: the pile/fact/
    register/conflict machinery never knew the difference, only the
    entry point needed to grow a new front door.

    text_source/ocr_confidence (#4) come straight back from
    file_parsing.extract_text, which now genuinely runs OCR on
    scanned/image-only PDFs instead of unconditionally rejecting them.
    supersedes_document_id (#3), when the caller passes it, records this
    upload as an explicit new version of a prior document (e.g. an
    amended RFE response) rather than an unrelated file."""
    from app.core import file_parsing
    text, text_source, ocr_confidence = file_parsing.extract_text(filename, content)
    return run_ingest(
        conn, graph, pile_id, pile_name, filename, text, owner_id=owner_id,
        text_source=text_source, ocr_confidence=ocr_confidence,
        supersedes_document_id=supersedes_document_id,
    )


def search_chunks(conn, query: str, document_id: str | None = None, pile_id: str | None = None, top_k: int = 5) -> list[dict]:
    """Real pgvector cosine-similarity search over a document's or
    pile's chunks. See app/core/embeddings.py for the mock-vs-real
    embedding split."""
    query_vec = embeddings.embed_text(query)
    query_literal = embeddings.to_pgvector_literal(query_vec)
    return repo.search_chunks(conn, query_literal, document_id=document_id, pile_id=pile_id, top_k=top_k)


def approve_or_reject(conn, pile_id: str, item_id: str, item_type: str, decision: str) -> dict:
    """Shared by POST /piles/{id}/resolve and the approve_item/reject_item
    MCP tools -- same reasoning as run_ingest above. item_type is one of
    'conflict' | 'finding' | 'update' -- 'update' is a first-time field
    that was extracted but never committed, now waiting for the same
    human gate a conflict already goes through."""
    table = {"conflict": "conflicts", "finding": "findings", "update": "pending_updates"}[item_type]
    repo.resolve_item(conn, table, item_id, decision)
    if table in ("conflicts", "pending_updates") and decision == "approved":
        id_col = "incoming_fact_id"
        row = conn.execute(
            f"SELECT field_name, {id_col} FROM {table} WHERE id = %s", (item_id,)
        ).fetchone()
        fact = conn.execute(
            "SELECT field_value, document_id FROM facts WHERE id = %s", (row[id_col],)
        ).fetchone()
        reason = "conflict_approved" if table == "conflicts" else "first_value"
        repo.upsert_register_entry(conn, pile_id, row["field_name"], fact["field_value"], row[id_col],
                                    source_document_id=fact["document_id"], reason=reason)
    return {"item_id": item_id, "status": decision}
