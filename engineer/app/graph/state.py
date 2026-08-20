"""
Shared state passed between graph nodes.

Design note: this state is what gets checkpointed to Postgres by
LangGraph's checkpointer after every node. That's what gives us
kill-and-resume for free -- if the process dies mid-run, re-invoking
the graph with the same thread_id replays from the last completed
node using this exact state, not from scratch.
"""
from __future__ import annotations

from typing import TypedDict, Literal, Optional
from typing_extensions import Annotated
import operator


class DocumentInput(TypedDict):
    document_id: str
    filename: str
    raw_text: str
    content_hash: str


class ExtractedFact(TypedDict):
    document_id: str
    field_name: str
    field_value: str
    char_start: int
    char_end: int
    confidence: float


class Conflict(TypedDict):
    field_name: str
    existing_value: Optional[str]
    incoming_value: str
    existing_fact_id: Optional[str]
    incoming_fact_id: str


class Finding(TypedDict):
    rule_id: str
    description: str
    severity: Literal["info", "warning", "blocking"]
    source_document_id: Optional[str]
    char_start: Optional[int]
    char_end: Optional[int]


class StageLog(TypedDict):
    stage_name: str
    status: Literal["done", "retried", "skipped", "escalated", "failed", "degraded"]
    notes: str
    input_tokens: int
    output_tokens: int
    cost_usd: float
    latency_s: float


class CaseGraphState(TypedDict):
    # identity
    pile_id: str
    run_id: str
    thread_id: str
    trigger: Literal["full_ingest", "incremental", "rule_check"]

    # inputs for this invocation (new/unprocessed docs only, for incremental runs)
    pending_documents: list[DocumentInput]

    # working data, accumulated across nodes.
    # `Annotated[..., operator.add]` tells LangGraph to append rather than
    # overwrite on each node's return -- needed so retries/parallel branches
    # don't clobber prior stage output.
    doc_classifications: Annotated[list[dict], operator.add]
    extracted_facts: Annotated[list[ExtractedFact], operator.add]
    conflicts: Annotated[list[Conflict], operator.add]
    findings: Annotated[list[Finding], operator.add]
    stage_log: Annotated[list[StageLog], operator.add]

    # control flags that let nodes route the graph (retry/skip/escalate)
    classification_confidence: float
    needs_human_escalation: bool
    retry_count: int
    # Set only by app.core.ingest_service.resume_after_human_classification
    # via graph.update_state(), after a real POST to
    # /runs/{run_id}/classification-decision. None until a human has
    # actually made a choice -- see await_human_classification_node.
    human_doc_type: Optional[str]

    # gate state
    awaiting_approval: bool
    approved_item_ids: list[str]
    rejected_item_ids: list[str]

    # cost tracking, per-stage additive
    # NOTE: cost/timing now lives directly on each stage_log entry
    # (see StageLog above) -- a single source of truth for "what
    # happened at this stage" instead of two lists that have to be
    # kept in sync by every caller (this used to be a separate
    # `stage_costs` list, which is exactly the kind of duplication
    # that caused the reconcile/check_rules double-bookkeeping bug --
    # see README "What broke").
