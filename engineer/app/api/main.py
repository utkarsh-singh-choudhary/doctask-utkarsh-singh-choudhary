"""
FastAPI surface. Every endpoint here has a matching MCP tool in
app/mcp/server.py exposing the same operations -- that's what makes
approval "a machine-callable operation" (behavior #4) rather than
something only reachable by clicking through a UI.
"""
from __future__ import annotations

import hashlib
import uuid

from fastapi import FastAPI, HTTPException, UploadFile, File, Form, Header, Depends
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, PlainTextResponse
from fastapi.exceptions import RequestValidationError
from pydantic import BaseModel
from psycopg.errors import InvalidTextRepresentation
from psycopg_pool import ConnectionPool

from app.db import repository as repo
from app.core import ingest_service, file_parsing, copilot
from app.api import auth
from app.graph.build import build_graph

from langgraph.checkpoint.postgres import PostgresSaver

app = FastAPI(title="Immigration Case Intelligence — doctask")

# Enables the review UI (frontend/, a static React app opened directly
# from disk or served on a different port) to call this API from a
# browser. Wide open on purpose: this is a local dev/demo tool, not a
# multi-tenant public deployment -- see README for the honest scope note.
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.exception_handler(InvalidTextRepresentation)
async def invalid_id_handler(request, exc):
    # A malformed pile_id/run_id (not a valid UUID) is a client error,
    # not a server failure -- names the cause instead of surfacing a
    # raw 500 from the database driver.
    return JSONResponse(status_code=400, content={"detail": "malformed id: expected a UUID"})


_checkpointer_cm = None
_checkpointer = None
_compiled_graph = None

# DEFAULT_RULESET now lives in app.core.ingest_service (shared with MCP);
# kept as an alias here so GET /piles/{id}/ruleset can still reference it.
DEFAULT_RULESET = ingest_service.DEFAULT_RULESET


def get_graph():
    """Lazily builds the compiled graph with a real Postgres-backed
    checkpointer. Lazy on purpose: importing this module (e.g. for
    tests that only need routing logic) shouldn't require a live DB."""
    global _checkpointer_cm, _checkpointer, _compiled_graph
    if _compiled_graph is None:
        pool = ConnectionPool(conninfo=repo.DB_DSN, max_size=5, kwargs={"autocommit": True})
        _checkpointer = PostgresSaver(pool)
        _checkpointer.setup()  # creates langgraph's own checkpoint tables if missing
        _compiled_graph = build_graph(_checkpointer)
    return _compiled_graph


def get_owner_id(x_api_key: str | None = Header(default=None, alias="X-API-Key")) -> str:
    """FastAPI dependency wrapping app.api.auth.require_owner with its own
    short-lived connection (auth lookups are cheap and independent of
    whatever connection the endpoint body opens for its real work).
    Also enforces the per-key rate limit here, so every authenticated
    route gets it for free without repeating the call at each endpoint."""
    with repo.get_conn() as conn:
        owner_id = auth.require_owner(conn, x_api_key)
        auth.check_rate_limit(conn, owner_id)
        return owner_id


class IngestRequest(BaseModel):
    pile_id: str | None = None
    pile_name: str | None = None
    filename: str
    raw_text: str

class ResolveRequest(BaseModel):
    item_id: str
    item_type: str  # "conflict" | "finding"
    decision: str   # "approved" | "rejected"


class CopilotTurn(BaseModel):
    role: str  # "you" | "copilot"
    text: str


class CopilotRequest(BaseModel):
    question: str
    prior_turns: list[CopilotTurn] | None = None


@app.post("/ingest/upload")
async def ingest_upload(
    file: UploadFile = File(...),
    pile_id: str | None = Form(None),
    pile_name: str | None = Form(None),
    owner_id: str = Depends(get_owner_id),
):
    """
    PDF/DOCX/txt/md upload path (see app.core.file_parsing). Closes
    the 'raw text only' cut. No OCR for scanned/image-only PDFs --
    that raises a clear 400 rather than silently ingesting nothing.
    """
    content = await file.read()
    with repo.get_conn() as conn:
        if pile_id:
            auth.require_pile_access(conn, pile_id, owner_id)
        try:
            return ingest_service.run_ingest_from_file(
                conn, get_graph(), pile_id, pile_name, file.filename, content, owner_id=owner_id,
            )
        except file_parsing.UnsupportedFileType as e:
            raise HTTPException(400, str(e))
        except RuntimeError as e:
            raise HTTPException(409, str(e))


@app.get("/documents/{document_id}/search")
def search_document(document_id: str, q: str, top_k: int = 5, owner_id: str = Depends(get_owner_id)):
    """
    Real pgvector cosine-similarity search over one document's chunks
    -- proves the vector-search wiring rather than just the schema
    existing. See app/core/embeddings.py for the mock-embedding
    caveat: this ranks by a deterministic pseudo-embedding, not
    real semantic similarity, in mock mode.
    """
    with repo.get_conn() as conn:
        return {"document_id": document_id, "query": q,
                "results": ingest_service.search_chunks(conn, q, document_id=document_id, top_k=top_k)}


@app.get("/piles/{pile_id}/search")
def search_pile(pile_id: str, q: str, top_k: int = 5, owner_id: str = Depends(get_owner_id)):
    with repo.get_conn() as conn:
        auth.require_pile_access(conn, pile_id, owner_id)
        return {"pile_id": pile_id, "query": q,
                "results": ingest_service.search_chunks(conn, q, pile_id=pile_id, top_k=top_k)}


@app.post("/piles")
def create_pile(name: str, owner_id: str = Depends(get_owner_id)):
    with repo.get_conn() as conn:
        pile_id = repo.create_pile(conn, name, owner_id)
        return {"pile_id": pile_id}


@app.post("/ingest")
def ingest_document(req: IngestRequest, owner_id: str = Depends(get_owner_id)):
    """Thin HTTP wrapper: all real logic lives in app.core.ingest_service.run_ingest,
    the exact same function app/mcp/server.py's ingest_document tool calls."""
    with repo.get_conn() as conn:
        if req.pile_id:
            auth.require_pile_access(conn, req.pile_id, owner_id)
        try:
            return ingest_service.run_ingest(
                conn, get_graph(), req.pile_id, req.pile_name, req.filename, req.raw_text, owner_id=owner_id,
            )
        except ValueError as e:
            raise HTTPException(400, str(e))
        except RuntimeError as e:
            raise HTTPException(409, str(e))


@app.get("/runs/{run_id}")
def get_run_status(run_id: str, owner_id: str = Depends(get_owner_id)):
    with repo.get_conn() as conn:
        run = repo.get_run(conn, run_id)
        if not run:
            raise HTTPException(404, "run not found")
        auth.require_pile_access(conn, str(run["pile_id"]), owner_id)
        stages = repo.get_run_stages(conn, run_id)
        return {"run": run, "stages": stages}


class ClassificationDecisionRequest(BaseModel):
    doc_type: str


@app.post("/runs/{run_id}/classification-decision")
def submit_classification_decision(
    run_id: str, req: ClassificationDecisionRequest, owner_id: str = Depends(get_owner_id)
):
    """
    Finding #1's fix: the actual mechanism for a human to supply the
    doc_type the graph is genuinely waiting on. Only valid while the
    run's status is 'awaiting_human_classification' (set by run_ingest
    when the graph pauses at await_human_classification -- see
    app/graph/build.py's interrupt_before). Resumes the same
    PostgresSaver-backed checkpointed graph that scripts/resume_run.py
    uses for kill/resume, via
    app.core.ingest_service.resume_after_human_classification.
    Matching MCP tool: submit_classification_decision.
    """
    with repo.get_conn() as conn:
        run = repo.get_run(conn, run_id)
        if not run:
            raise HTTPException(404, "run not found")
        auth.require_pile_access(conn, str(run["pile_id"]), owner_id)
        try:
            return ingest_service.resume_after_human_classification(
                conn, get_graph(), run_id, req.doc_type,
            )
        except ValueError as e:
            raise HTTPException(400, str(e))


class RulesetRequest(BaseModel):
    rules: list[dict]


@app.post("/piles/{pile_id}/ruleset")
def set_ruleset(pile_id: str, req: RulesetRequest, owner_id: str = Depends(get_owner_id)):
    """
    'The user hands it the rules they care about' -- a compliance
    checklist, a contract playbook, a style guide -- made real per pile
    rather than the single hardcoded DEFAULT_RULESET. Each rule:
    {"id": "R-...", "requires_field": "...", "description": "...",
     "severity": "blocking"|"warning"|"info"}. Every ingest against this
    pile from now on checks against this ruleset, not the default one.
    """
    for r in req.rules:
        missing = {"id", "requires_field", "description", "severity"} - r.keys()
        if missing:
            raise HTTPException(400, f"rule missing required keys: {sorted(missing)}")
    with repo.get_conn() as conn:
        auth.require_pile_access(conn, pile_id, owner_id)
        ruleset_id = repo.set_ruleset(conn, pile_id, req.rules)
        return {"pile_id": pile_id, "ruleset_id": ruleset_id, "rule_count": len(req.rules)}


@app.get("/piles/{pile_id}/ruleset")
def get_ruleset(pile_id: str, owner_id: str = Depends(get_owner_id)):
    with repo.get_conn() as conn:
        auth.require_pile_access(conn, pile_id, owner_id)
        rules = repo.get_active_ruleset(conn, pile_id)
        return {
            "pile_id": pile_id,
            "rules": rules if rules is not None else DEFAULT_RULESET,
            "is_default": rules is None,
        }


@app.get("/piles/{pile_id}/cost")
def get_pile_cost(pile_id: str, owner_id: str = Depends(get_owner_id)):
    """
    Behavior #10, at the pile level rather than a single run: what has
    this whole case cost so far, and where did the time/money go,
    stage by stage, across every ingest against it.
    """
    with repo.get_conn() as conn:
        auth.require_pile_access(conn, pile_id, owner_id)
        return repo.get_pile_cost(conn, pile_id)


@app.get("/piles/{pile_id}/pending")
def list_pending(pile_id: str, owner_id: str = Depends(get_owner_id)):
    with repo.get_conn() as conn:
        auth.require_pile_access(conn, pile_id, owner_id)
        return repo.get_pending_items(conn, pile_id)


@app.post("/piles/{pile_id}/resolve")
def resolve_item(pile_id: str, req: ResolveRequest, owner_id: str = Depends(get_owner_id)):
    """
    Behavior #3: items are approved/rejected individually. Rejecting one
    conflict/finding never discards the rest -- this touches exactly one
    row. Shared with the approve_item/reject_item MCP tools via
    app.core.ingest_service.approve_or_reject.
    """
    with repo.get_conn() as conn:
        auth.require_pile_access(conn, pile_id, owner_id)
        return ingest_service.approve_or_reject(conn, pile_id, req.item_id, req.item_type, req.decision)


@app.get("/piles/{pile_id}/register")
def get_register(pile_id: str, owner_id: str = Depends(get_owner_id)):
    with repo.get_conn() as conn:
        auth.require_pile_access(conn, pile_id, owner_id)
        return repo.get_register(conn, pile_id)


@app.get("/piles/{pile_id}/documents")
def list_documents(pile_id: str, owner_id: str = Depends(get_owner_id)):
    """Backs the Sources view: every document ingested into this pile,
    newest first. Real data only -- no raw_text (use the per-document
    endpoint below for that, since it can be large)."""
    with repo.get_conn() as conn:
        auth.require_pile_access(conn, pile_id, owner_id)
        return {"pile_id": pile_id, "documents": repo.list_documents(conn, pile_id)}


@app.get("/piles/{pile_id}/documents/{document_id}")
def get_document(pile_id: str, document_id: str, owner_id: str = Depends(get_owner_id)):
    """Backs the X-ray view: returns the full source text so the
    frontend can highlight the exact char_start:char_end span behind
    any fact. Scoped to pile_id -- see repo.get_document."""
    with repo.get_conn() as conn:
        auth.require_pile_access(conn, pile_id, owner_id)
        doc = repo.get_document(conn, pile_id, document_id)
    if doc is None:
        raise HTTPException(status_code=404, detail="document not found in this pile")
    return doc


@app.post("/piles/{pile_id}/copilot")
def ask_copilot(pile_id: str, req: CopilotRequest, owner_id: str = Depends(get_owner_id)):
    """
    Case Copilot: a real Anthropic model call (when ANTHROPIC_API_KEY is
    set) that answers a free-text question about this one pile, grounded
    in the register/pending/cost data plus the *full* change-history
    timeline (so "why did this change" has real evidence to answer from),
    with the conversation's own prior turns passed along so follow-ups
    resolve correctly. No tools given to the model, no write access.
    Falls back to a deterministic heuristic (same behavior as LLMClient's
    mock mode) when no key is set or the call fails -- see app/core/copilot.py.
    """
    with repo.get_conn() as conn:
        auth.require_pile_access(conn, pile_id, owner_id)
        register = repo.get_register(conn, pile_id)
        pending = repo.get_pending_items(conn, pile_id)
        cost = repo.get_pile_cost(conn, pile_id)
        history = repo.get_register_timeline(conn, pile_id)
    prior_turns = [t.model_dump() for t in (req.prior_turns or [])]
    return copilot.answer(req.question, register, pending, cost, history=history, prior_turns=prior_turns)


@app.get("/metrics")
def get_metrics():
    """
    Hand-rolled Prometheus exposition format. Percentiles come straight
    from Postgres (percentile_cont over runs.started_at/finished_at),
    not an in-process deque -- so restarting the API process doesn't
    reset them, and every run this deployment has ever completed
    contributes, not just the ones since the last restart. This matters
    for a system whose whole premise is "stays alive" across a growing
    pile over a long lifetime, where an in-memory rolling window would
    quietly go stale exactly when you'd want history the most.
    Only completed runs (finished_at IS NOT NULL) count toward latency --
    a run still in flight has no duration yet, and including a NULL
    would either error the percentile calc or silently distort it.
    """
    with repo.get_conn() as conn:
        totals = conn.execute(
            "SELECT count(*) AS total_runs, "
            "count(*) FILTER (WHERE status = 'awaiting_approval' OR status = 'committed') AS processed, "
            "count(*) FILTER (WHERE status = 'failed') AS failed "
            "FROM runs"
        ).fetchone()

        latency = conn.execute(
            "SELECT "
            "percentile_cont(0.50) WITHIN GROUP (ORDER BY EXTRACT(EPOCH FROM (finished_at - started_at))) AS p50, "
            "percentile_cont(0.95) WITHIN GROUP (ORDER BY EXTRACT(EPOCH FROM (finished_at - started_at))) AS p95, "
            "percentile_cont(0.99) WITHIN GROUP (ORDER BY EXTRACT(EPOCH FROM (finished_at - started_at))) AS p99 "
            "FROM runs WHERE finished_at IS NOT NULL"
        ).fetchone()

        stage_failures = conn.execute(
            "SELECT count(*) AS n FROM run_stages WHERE status IN ('failed', 'escalated')"
        ).fetchone()

        pending_reviews = conn.execute(
            "SELECT "
            "(SELECT count(*) FROM conflicts WHERE status = 'pending') "
            "+ (SELECT count(*) FROM findings WHERE status = 'pending') AS n"
        ).fetchone()

    def _fmt(v):
        return "0" if v is None else f"{v:.4f}"

    lines = [
        "# HELP doctask_runs_total Total ingest runs created",
        "# TYPE doctask_runs_total counter",
        f"doctask_runs_total {totals['total_runs']}",
        "# HELP doctask_runs_processed_total Runs that reached awaiting_approval or committed",
        "# TYPE doctask_runs_processed_total counter",
        f"doctask_runs_processed_total {totals['processed']}",
        "# HELP doctask_runs_failed_total Runs that ended in failed status",
        "# TYPE doctask_runs_failed_total counter",
        f"doctask_runs_failed_total {totals['failed']}",
        "# HELP doctask_stage_failures_total Individual stage failures/escalations across all runs",
        "# TYPE doctask_stage_failures_total counter",
        f"doctask_stage_failures_total {stage_failures['n']}",
        "# HELP doctask_pending_reviews Unresolved conflicts and findings awaiting a human decision",
        "# TYPE doctask_pending_reviews gauge",
        f"doctask_pending_reviews {pending_reviews['n']}",
        "# HELP doctask_run_latency_seconds Ingest run wall-clock duration, computed server-side over all completed runs",
        "# TYPE doctask_run_latency_seconds summary",
        f'doctask_run_latency_seconds{{quantile="0.5"}} {_fmt(latency["p50"])}',
        f'doctask_run_latency_seconds{{quantile="0.95"}} {_fmt(latency["p95"])}',
        f'doctask_run_latency_seconds{{quantile="0.99"}} {_fmt(latency["p99"])}',
    ]
    return PlainTextResponse("\n".join(lines) + "\n", media_type="text/plain; version=0.0.4")


@app.get("/piles/{pile_id}/diff")
def get_diff(pile_id: str, field_name: str | None = None, owner_id: str = Depends(get_owner_id)):
    """
    The real answer to 'what changed, when, and because of which
    source' -- an ordered timeline per field, each entry pointing at
    the exact document that caused it. Not just the current snapshot.
    """
    with repo.get_conn() as conn:
        auth.require_pile_access(conn, pile_id, owner_id)
        timeline = repo.get_register_timeline(conn, pile_id, field_name)
        return {
            "pile_id": pile_id,
            "changes": [
                {
                    "field_name": row["field_name"],
                    "old_value": row["old_value"],
                    "new_value": row["new_value"],
                    "changed_at": row["changed_at"],
                    "reason": row["reason"],
                    "source_document": row["source_filename"],
                    "source_document_id": str(row["source_document_id"]),
                }
                for row in timeline
            ],
        }
