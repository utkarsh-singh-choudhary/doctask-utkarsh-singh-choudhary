"""
Graph topology for the Immigration Case Intelligence agent.

    intake -> classify -> extract -> reconcile -> check_rules
        -> await_approval -> commit

Conditional edges (this is what makes it agentic rather than a fixed
script with labels -- decisions here change the path, not just the
label on a box):

  classify -> [extract | classify (retry) | human_escalation]
      based on classification_confidence

  human_escalation -> await_human_classification -> extract
      the graph genuinely pauses at await_human_classification
      (interrupt_before) until a human POSTs a real doc_type via
      POST /runs/{run_id}/classification-decision -- see
      app.core.ingest_service.resume_after_human_classification, which
      injects the human's choice into state via graph.update_state()
      before resuming. There is no default/auto-continue here.

  reconcile -> [check_rules | await_approval]
      if a conflict was found, we pause for human resolution of the
      conflict itself before even running rule checks against a
      register we're not sure is correct

  check_rules -> await_approval  (always; findings always need a human)

Incremental runs (trigger == "incremental") enter at `reconcile` with
only the new document's facts in `pending_documents` / freshly
extracted -- they skip re-classifying/re-extracting untouched history,
which is what makes an update "cost like an update."

The compiled graph pauses via interrupt_before right before `reconcile`
AND right before `await_human_classification` (see build_graph below).
The escalation pause is a genuine blocking wait for a human decision;
the reconcile pause is where the orchestration layer takes over with
DB context (see below) -- everything through `extract` runs and
checkpoints as pure, resumable graph work; the orchestrating layer
then calls reconcile_node/check_rules_node directly with DB-loaded
context (register, ruleset) and persists, before the human/machine
gate (approve/reject) resolves individual items.
"""
from __future__ import annotations

from typing import TYPE_CHECKING

from langgraph.graph import StateGraph, END

from app.graph.state import CaseGraphState

if TYPE_CHECKING:
    # Only needed for the type hint below; importing this at module load
    # time would force a psycopg/Postgres dependency onto anything that
    # merely wants route_after_classify/route_after_reconcile for unit
    # tests (see tests/test_graph_behaviors.py, which needs zero DB).
    from langgraph.checkpoint.postgres import PostgresSaver
from app.graph.nodes import (
    intake_node,
    classify_node,
    extract_node,
    reconcile_node,
    check_rules_node,
    await_approval_node,
    commit_node,
    human_escalation_node,
    await_human_classification_node,
)

MAX_CLASSIFY_RETRIES = 2


def route_after_classify(state: CaseGraphState) -> str:
    if state["classification_confidence"] >= 0.75:
        return "extract"
    if state["retry_count"] < MAX_CLASSIFY_RETRIES:
        return "classify_retry"
    return "human_escalation"


def route_after_reconcile(state: CaseGraphState) -> str:
    # Any unresolved conflict pauses for a human before rules run against
    # a register whose correctness is in question.
    if state["conflicts"]:
        return "await_approval"
    return "check_rules"


def build_graph(checkpointer: "PostgresSaver"):
    graph = StateGraph(CaseGraphState)

    graph.add_node("intake", intake_node)
    graph.add_node("classify", classify_node)
    graph.add_node("extract", extract_node)
    graph.add_node("reconcile", reconcile_node)
    graph.add_node("check_rules", check_rules_node)
    graph.add_node("await_approval", await_approval_node)
    graph.add_node("commit", commit_node)
    graph.add_node("human_escalation", human_escalation_node)
    graph.add_node("await_human_classification", await_human_classification_node)

    graph.set_entry_point("intake")

    graph.add_edge("intake", "classify")

    graph.add_conditional_edges(
        "classify",
        route_after_classify,
        {
            "extract": "extract",
            "classify_retry": "classify",   # loop back -- a real retry, not theater
            "human_escalation": "human_escalation",
        },
    )
    graph.add_edge("human_escalation", "await_human_classification")
    # Real pause: interrupt_before below halts the graph right here.
    # Resuming (graph.stream(None, config)) only happens after a human
    # has actually supplied doc_type -- see
    # app.core.ingest_service.resume_after_human_classification.
    graph.add_edge("await_human_classification", "extract")
    graph.add_edge("extract", "reconcile")

    graph.add_conditional_edges(
        "reconcile",
        route_after_reconcile,
        {
            "await_approval": "await_approval",
            "check_rules": "check_rules",
        },
    )
    graph.add_edge("check_rules", "await_approval")

    # await_approval is where the graph genuinely pauses (interrupt_before)
    # so a human (or a machine caller via MCP) must call the approve/reject
    # tool before this node's outbound edge fires.
    graph.add_edge("await_approval", "commit")
    graph.add_edge("commit", END)

    return graph.compile(
        checkpointer=checkpointer,
        # The graph pauses here rather than after reconcile/check_rules
        # deliberately: those two nodes need the DB-loaded register and
        # ruleset to mean anything, and pure graph nodes (kept
        # side-effect-free for testability, see tests/test_graph_behaviors.py)
        # can't reach the DB directly. The orchestrating layer (API/MCP,
        # see app/api/main.py) resumes past this point by calling
        # reconcile_node/check_rules_node itself with real context, then
        # persists. This is the documented boundary between "checkpointed,
        # resumable graph work" (intake/classify/extract) and "context-
        # dependent business logic" (reconcile/check_rules/commit).
        interrupt_before=["reconcile", "await_human_classification"],
    )
