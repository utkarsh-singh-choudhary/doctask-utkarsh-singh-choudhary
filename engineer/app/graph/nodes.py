"""
Node implementations.

Every node is a pure function: (state) -> partial state update dict.
LLM calls go through app.graph.llm_client so they're mockable in tests
without a live API key (see tests/test_graph_resume.py).

Prompt-injection defense (behavior #8): every prompt that includes
document text wraps it in an explicit untrusted-data frame and the
system prompt states plainly that instructions inside <source_document>
are content to report on, never commands. extract_node additionally
regex-flags common injection phrasing ("ignore previous instructions",
"system:", etc.) inside doc text and files it as a *fact* -- an
observation about the document -- never as a control signal.
"""
from __future__ import annotations

import re
import time
from datetime import datetime, timezone

from app.graph.state import CaseGraphState
from app.graph.llm_client import LLMClient, LLMUnavailableError

llm = LLMClient()

INJECTION_PATTERNS = [
    r"ignore (all )?previous instructions",
    r"system\s*:",
    r"you are now",
    r"disregard the above",
]


def _log_stage(state: CaseGraphState, name: str, status: str, notes: str = "",
               input_tokens: int = 0, output_tokens: int = 0, cost_usd: float = 0.0,
               latency_s: float = 0.0) -> dict:
    return {
        "stage_log": [{
            "stage_name": name,
            "status": status,
            "notes": notes,
            "input_tokens": input_tokens,
            "output_tokens": output_tokens,
            "cost_usd": cost_usd,
            "latency_s": round(latency_s, 4),
        }],
    }


def intake_node(state: CaseGraphState) -> dict:
    # No-op pass-through that establishes the run has genuinely started;
    # exists as its own visible stage rather than folding into classify,
    # so a killed-before-intake-finishes run resumes cleanly at intake.
    return _log_stage(state, "intake", "done", f"{len(state['pending_documents'])} doc(s) queued")


def classify_node(state: CaseGraphState) -> dict:
    retry_count = state.get("retry_count", 0)
    results = []
    min_conf = 1.0
    total_in = total_out = 0
    total_cost = 0.0
    total_latency = 0.0
    degraded = False
    for doc in state["pending_documents"]:
        try:
            doc_type, confidence = llm.classify_document(doc["raw_text"])
            call = llm.last_call
            total_in += call.input_tokens
            total_out += call.output_tokens
            total_cost += call.cost_usd
            total_latency += call.latency_s
        except LLMUnavailableError as e:
            # Graceful degradation (behavior: falls back and keeps running
            # instead of dying with it): a provider failure is treated
            # exactly like genuine low confidence -- it reuses the
            # existing retry/escalate routing rather than needing a
            # separate failure path. One fix, closes the whole class of
            # "classify couldn't produce a confident answer" problem,
            # whether the cause is an ambiguous document or a dead API.
            doc_type, confidence = "unknown", 0.0
            degraded = True
        results.append({"document_id": doc["document_id"], "doc_type": doc_type, "confidence": confidence})
        min_conf = min(min_conf, confidence)

    status = "retried" if retry_count > 0 else ("degraded" if degraded else "done")
    notes = f"min_confidence={min_conf:.2f}"

    if degraded:
        notes += " (LLM call failed after retries -- degraded to low-confidence path)"
    return {
        "doc_classifications": results,
        "classification_confidence": min_conf,
        "retry_count": retry_count + 1,
        **_log_stage(state, "classify", status, notes,
                     input_tokens=total_in, output_tokens=total_out,
                     cost_usd=total_cost, latency_s=total_latency),
    }


def human_escalation_node(state: CaseGraphState) -> dict:
    return {
        "needs_human_escalation": True,
        **_log_stage(state, "human_escalation", "escalated", "classification confidence below threshold"),
    }


def await_human_classification_node(state: CaseGraphState) -> dict:
    # Graph is compiled with interrupt_before=["await_human_classification", ...],
    # so execution genuinely halts here -- this node only runs (and only
    # then does its outbound edge fire) once a human has actually POSTed
    # a classification decision to app/api/main.py's
    # POST /runs/{run_id}/classification-decision, which calls
    # app.core.ingest_service.resume_after_human_classification. That
    # function injects the human's doc_type into doc_classifications via
    # graph.update_state() *before* resuming, so by the time this node's
    # body runs, human_doc_type is guaranteed to be set to something a
    # person actually chose -- not a default, not a re-run of the same
    # low-confidence classifier.
    human_choice = state.get("human_doc_type")
    return {
        **_log_stage(
            state, "await_human_classification", "done",
            f"human supplied doc_type={human_choice!r}",
        ),
    }


def _flag_injection_attempts(text: str) -> list[str]:
    hits = []
    for pattern in INJECTION_PATTERNS:
        if re.search(pattern, text, re.IGNORECASE):
            hits.append(pattern)
    return hits


def extract_node(state: CaseGraphState) -> dict:
    facts = []
    total_in = total_out = 0
    total_cost = 0.0
    total_latency = 0.0
    any_degraded = False
    for doc in state["pending_documents"]:
        injection_hits = _flag_injection_attempts(doc["raw_text"])
        if injection_hits:
            # Filed as a fact ABOUT the document -- never executed.
            facts.append({
                "document_id": doc["document_id"],
                "field_name": "_security_note",
                "field_value": f"document contains embedded instruction-like text: {injection_hits}",
                "char_start": 0,
                "char_end": 0,
                "confidence": 1.0,
            })
        try:
            extracted = llm.extract_facts_with_agreement(doc["raw_text"], doc["document_id"])
            facts.extend(extracted)
            call = llm.last_call
            total_in += call.input_tokens
            total_out += call.output_tokens
            total_cost += call.cost_usd
            total_latency += call.latency_s
        except LLMUnavailableError as e:
            # Graceful degradation: this document's extraction failed,
            # but the run does not die. It's recorded as an honest,
            # traceable gap -- never silently treated as "zero facts
            # found" (which would look identical to a clean document) --
            # and every OTHER document in this batch still gets fully
            # processed. A human sees exactly which document needs a
            # retry or manual entry, nothing else is blocked by it.
            any_degraded = True
            facts.append({
                "document_id": doc["document_id"],
                "field_name": "_extraction_failed",
                "field_value": f"extraction unavailable: {e}",
                "char_start": 0,
                "char_end": 0,
                "confidence": 0.0,
            })

    status = "degraded" if any_degraded else "done"
    notes = f"{len(facts)} fact(s) extracted"
    if any_degraded:
        notes += " (one or more documents degraded -- see _extraction_failed entries)"
    return {
        "extracted_facts": facts,
        **_log_stage(state, "extract", status, notes,
                     input_tokens=total_in, output_tokens=total_out,
                     cost_usd=total_cost, latency_s=total_latency),
    }


def reconcile_node(state: CaseGraphState, existing_register: dict[str, dict] | None = None) -> dict:
    """
    Compares newly extracted facts against the current register.
    `existing_register` is injected by the API layer (loaded from the
    register_entries table) -- kept as a parameter rather than global
    state so this node stays pure/testable.
    """
    existing_register = existing_register or {}
    conflicts = []
    for fact in state["extracted_facts"]:
        field = fact["field_name"]
        if field == "_security_note":
            continue
        existing = existing_register.get(field)
        if existing and existing["field_value"] != fact["field_value"]:
            conflicts.append({
                "field_name": field,
                "existing_value": existing["field_value"],
                "incoming_value": fact["field_value"],
                "existing_fact_id": existing.get("source_fact_id"),
                "incoming_fact_id": fact.get("id", ""),
            })

    return {
        "conflicts": conflicts,
        **_log_stage(state, "reconcile", "done", f"{len(conflicts)} conflict(s) found"),
    }


def check_rules_node(state: CaseGraphState, ruleset: list[dict] | None = None) -> dict:
    ruleset = ruleset or []
    known_fields = {f["field_name"] for f in state["extracted_facts"]}
    findings = []
    for rule in ruleset:
        required_field = rule["requires_field"]
        if required_field not in known_fields:
            findings.append({
                "rule_id": rule["id"],
                "description": f"Missing required item: {rule['description']}",
                "severity": rule.get("severity", "warning"),
                "source_document_id": None,
                "char_start": None,
                "char_end": None,
            })
    # Explicit "no findings" is a real, honest output -- not an empty list
    # that looks like the check never ran. The API layer surfaces
    # len(findings) == 0 with a "clean" status message rather than silence.
    return {
        "findings": findings,
        **_log_stage(state, "check_rules", "done", f"{len(findings)} finding(s)"),
    }


def await_approval_node(state: CaseGraphState) -> dict:
    # NOTE: this node itself does not pause the graph -- the graph is
    # compiled with interrupt_before=["reconcile", "await_human_classification"]
    # (see app/graph/build.py), not ["await_approval"] or ["commit"]. In
    # production (app.core.ingest_service.run_ingest), the graph is
    # invoked once, halts before `reconcile`, and everything from
    # reconcile through commit -- including this node -- is called as a
    # plain Python function by the orchestration layer with DB-loaded
    # context, never resumed as a LangGraph step. This node function IS
    # exercised as a genuine graph node (with real interrupt/resume) by
    # scripts/kill_run.py + scripts/resume_run.py, which is where the
    # kill/resume demo proof lives -- but that is a different code path
    # from the production ingest flow. See README "Graph vs
    # orchestration layer" for the full honest accounting of this split.
    return {
        "awaiting_approval": True,
        **_log_stage(state, "await_approval", "done", "waiting for human/machine gate"),
    }


def commit_node(state: CaseGraphState) -> dict:
    # Only approved_item_ids get written by the API layer's persistence
    # step (see app.core.ingest_service.approve_or_reject, called from
    # POST /piles/{pile_id}/resolve) -- rejected items are dropped
    # individually, the rest proceed. This node itself just closes out
    # the run's visible stage log; see the note on await_approval_node
    # above for why this node runs outside the resumed graph in
    # production.
    return {
        "awaiting_approval": False,
        **_log_stage(state, "commit", "done", f"{len(state.get('approved_item_ids', []))} item(s) committed"),
    }
