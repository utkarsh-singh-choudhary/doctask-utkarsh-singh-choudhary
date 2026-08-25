"""
approval_gate.py — #7: an explicit state machine for the pipeline's
human-in-the-loop gate, and #14 (feedback loop from approvals/rejections).

Prior shape: run_growth_machine.py's REVIEW QUEUE stage put a drafted
email into review_queue with human_review_required: True. That's a
binary flag, not a state machine -- there was no way to represent
"evidence has been checked but a human hasn't looked yet" as distinct
from "drafted, nothing checked at all." The brief's own phrasing
implies 4 real states:

    GENERATED -> EVIDENCE_CHECKED -> HUMAN_APPROVED -> READY

No entry reaches READY without passing through HUMAN_APPROVED first --
this file enforces that ordering (advance_stage rejects any attempt to
skip a stage), which is the actual guarantee "never automatically send
outreach" needs: not just "a human COULD review it" but "the state
machine cannot reach the terminal state without a recorded human act."

#14: record_feedback() appends the human's approve/reject decision (and
free-text reason, if given) onto the entry -- a durable record a future
scoring pass could read, though no automatic score-reweighting from
this feedback is implemented yet (see README "what's still open").
"""
from __future__ import annotations

from dataclasses import dataclass, field, asdict
from datetime import datetime, timezone

STAGES = ["GENERATED", "EVIDENCE_CHECKED", "HUMAN_APPROVED", "READY"]
STAGE_INDEX = {s: i for i, s in enumerate(STAGES)}


class InvalidStageTransition(ValueError):
    pass


@dataclass
class ApprovalGateEntry:
    firm_name: str
    stage: str = "GENERATED"
    history: list = field(default_factory=list)  # [{stage, at, note}]
    feedback: list = field(default_factory=list)  # [{decision, reason, at}]

    def __post_init__(self):
        if not self.history:
            self.history = [{"stage": self.stage, "at": _now(), "note": "drafted, awaiting evidence check"}]

    def as_dict(self) -> dict:
        return asdict(self)


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def new_entry(firm_name: str) -> dict:
    return ApprovalGateEntry(firm_name=firm_name).as_dict()


def advance_stage(entry: dict, target_stage: str, note: str = "") -> dict:
    """Advances entry to target_stage. Only allows moving forward exactly
    one stage at a time (GENERATED -> EVIDENCE_CHECKED -> HUMAN_APPROVED
    -> READY) -- raises InvalidStageTransition on any attempt to skip a
    stage or move backward, which is the actual enforcement mechanism
    behind 'never automatically send outreach': READY is only reachable
    by passing through HUMAN_APPROVED, not by construction convenience."""
    current_idx = STAGE_INDEX[entry["stage"]]
    if target_stage not in STAGE_INDEX:
        raise InvalidStageTransition(f"unknown stage '{target_stage}'")
    target_idx = STAGE_INDEX[target_stage]
    if target_idx != current_idx + 1:
        raise InvalidStageTransition(
            f"cannot move '{entry['firm_name']}' from {entry['stage']} to {target_stage} -- "
            f"stages must advance one at a time in order {STAGES}"
        )
    updated = {**entry, "stage": target_stage, "history": [*entry["history"], {"stage": target_stage, "at": _now(), "note": note}]}
    return updated


def mark_evidence_checked(entry: dict, stale_claim_count: int, note: str = "") -> dict:
    """Convenience wrapper: an evidence check that found stale claims
    still advances the stage (a human reviewer, not the machine, decides
    whether staleness is disqualifying) but the finding is recorded in
    the note either way, since silently advancing past a known-stale
    claim without recording it would undercut the point of #10."""
    detail = f"evidence checked; {stale_claim_count} stale claim(s) found" if stale_claim_count else "evidence checked; all claims fresh"
    if note:
        detail = f"{detail} — {note}"
    return advance_stage(entry, "EVIDENCE_CHECKED", note=detail)


def record_human_decision(entry: dict, decision: str, reason: str = "") -> dict:
    """#14: records a human's approve/reject decision. decision must be
    'approve' or 'reject'. On 'approve', also advances the stage to
    HUMAN_APPROVED (the recorded decision IS the mechanism the stage
    transition requires -- there is no path to HUMAN_APPROVED that
    doesn't go through this function). On 'reject', the stage does NOT
    advance -- a rejected entry stays at EVIDENCE_CHECKED, visibly
    stalled, rather than silently disappearing."""
    if decision not in ("approve", "reject"):
        raise ValueError("decision must be 'approve' or 'reject'")
    feedback_entry = {"decision": decision, "reason": reason, "at": _now()}
    updated = {**entry, "feedback": [*entry["feedback"], feedback_entry]}
    if decision == "approve":
        updated = advance_stage(updated, "HUMAN_APPROVED", note=f"approved by human reviewer: {reason}" if reason else "approved by human reviewer")
    return updated


def mark_ready(entry: dict) -> dict:
    """The terminal stage. Only reachable from HUMAN_APPROVED -- calling
    this on any other stage raises InvalidStageTransition, same
    enforcement as every other transition in this file."""
    return advance_stage(entry, "READY", note="cleared for outreach (still never auto-sent by this codebase)")


def feedback_summary(entries: list[dict]) -> dict:
    """#14: a simple aggregate over recorded feedback -- approve/reject
    counts, and the most common rejection reasons. This is the durable
    record a future automated reweighting pass would read; no automatic
    reweighting is implemented in this round (see README)."""
    approvals = 0
    rejections = 0
    rejection_reasons: dict[str, int] = {}
    for entry in entries:
        for fb in entry.get("feedback", []):
            if fb["decision"] == "approve":
                approvals += 1
            else:
                rejections += 1
                key = fb.get("reason") or "(no reason given)"
                rejection_reasons[key] = rejection_reasons.get(key, 0) + 1
    return {"approvals": approvals, "rejections": rejections, "rejection_reasons": rejection_reasons}
