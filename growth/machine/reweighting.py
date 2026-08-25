"""
reweighting.py — #14 (the second half): automatic ICP-score reweighting
from recorded human approval/rejection feedback.

Every prior round captured feedback as a durable record
(approval_gate.record_human_decision) but nothing read it back into
scoring — the data existed, nothing learned from it. This module
closes that: learn_adjustments() reads the persisted decisions written
by record_review_decision.py and derives a small per-component weight
multiplier for icp_score.py's five scoring components; apply_adjustments()
uses those multipliers to compute an ADJUSTED score alongside the
original, never in place of it.

THE ACTUAL LEARNING RULE, STATED PLAINLY (this is heuristic, not ML)
For each recorded decision, compare which components scored strongly
(>=60% of that component's max points) against whether a human agreed
with the machine's call:
  - APPROVED firm, component scored strongly  -> that component's
    signal correctly identified a real fit; nudge its weight UP
  - REJECTED firm, component scored strongly  -> that component's
    signal was present but didn't predict a real fit this time; nudge
    its weight DOWN (it's over-trusted relative to what happened)
Each nudge is +/- LEARNING_RATE (default 0.03), clamped so no
component's multiplier ever leaves [0.5, 1.5] — bounded specifically so
a small or skewed feedback sample can't zero out or double a whole
scoring dimension; this is meant to be a gentle correction, not a
retrain. This is a genuinely naive rule (no cross-validation, no
statistical significance test, no regularization against overfitting a
handful of decisions) — stated honestly as a first pass, not
represented as anything more sophisticated than it is.

WHY THE ADJUSTED SCORE DOESN'T CONTROL QUALIFY/REJECT AUTOMATICALLY
run_growth_machine.py's actual qualify/reject gate still runs on
icp_score.py's original, unweighted score. icp_score_adjusted is
attached to every scored firm as an additional, visible signal — not
swapped in to silently change which firms get contacted. Given how
naive the learning rule above is, letting it silently steer real
qualify/reject decisions without a human ever reviewing the adjustment
itself would be the same "silent" failure mode the rest of this
codebase goes out of its way to avoid (see: never-send-automatically,
the approval gate's own stage enforcement, negative-signal audit
preservation). A future round could flip this on with an explicit
opt-in flag once there's enough decision volume to trust it; that flag
does not exist yet.
"""
from __future__ import annotations

import json
from pathlib import Path

from icp_score import PRIORITY_A_THRESHOLD, PRIORITY_B_THRESHOLD

# Mirrors icp_score.py's own documented weights (see its module
# docstring) — duplicated here rather than imported because icp_score.py
# doesn't expose them as a structured constant; if icp_score.py's
# weights ever change, this dict must be updated to match, and there's
# no way to catch that automatically short of adding the constant to
# icp_score.py itself (a reasonable follow-up, not done in this round
# to avoid touching icp_score.py at all — every other new module this
# round instead layered on top of it as a post-processing step, same
# pattern here).
COMPONENT_MAX_POINTS = {
    "firm_size_fit": 30,
    "practice_area_fit": 25,
    "pain_signal_strength": 20,
    "public_evidence_fit": 15,
    "practice_focus_fit": 10,
}

LEARNING_RATE = 0.03
MIN_MULTIPLIER = 0.5
MAX_MULTIPLIER = 1.5
STRONG_COMPONENT_THRESHOLD = 0.6  # fraction of a component's max points to count as "scored strongly"

DEFAULT_ADJUSTMENTS_PATH = Path(__file__).resolve().parent / "data" / "learned_weight_adjustments.json"
DEFAULT_DECISIONS_PATH = Path(__file__).resolve().parent / "data" / "review_decisions.json"


def default_adjustments() -> dict:
    return {component: 1.0 for component in COMPONENT_MAX_POINTS}


def load_adjustments(path: Path = DEFAULT_ADJUSTMENTS_PATH) -> dict:
    """Returns persisted adjustments, or the identity (all 1.0x) if none
    have been learned yet -- a fresh install behaves exactly like no
    reweighting exists at all, which is the correct default."""
    if not path.exists():
        return default_adjustments()
    return json.loads(path.read_text())


def save_adjustments(adjustments: dict, path: Path = DEFAULT_ADJUSTMENTS_PATH) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(adjustments, indent=2) + "\n")


def learn_adjustments(decisions: list[dict], starting_adjustments: dict | None = None) -> dict:
    """decisions is the list persisted by record_review_decision.py --
    each has icp_breakdown_at_review_time and gate_entry.feedback (the
    real approval_gate history). Returns a NEW adjustments dict (does
    not mutate starting_adjustments)."""
    adjustments = dict(starting_adjustments or default_adjustments())

    for record in decisions:
        breakdown = record.get("icp_breakdown_at_review_time")
        if not breakdown:
            continue  # a decision recorded before breakdown was captured -- nothing to learn from
        feedback_entries = record.get("gate_entry", {}).get("feedback", [])
        if not feedback_entries:
            continue
        # A firm can accumulate more than one feedback entry over time
        # (re-reviewed after a prior rejection); learn from each one --
        # each recorded decision is a real, distinct human judgment.
        for fb in feedback_entries:
            decision = fb["decision"]
            for component, max_points in COMPONENT_MAX_POINTS.items():
                points = breakdown.get(component, 0)
                scored_strongly = (points / max_points) >= STRONG_COMPONENT_THRESHOLD if max_points else False
                if not scored_strongly:
                    continue
                direction = LEARNING_RATE if decision == "approve" else -LEARNING_RATE
                adjustments[component] = round(
                    max(MIN_MULTIPLIER, min(MAX_MULTIPLIER, adjustments[component] + direction)), 4
                )

    return adjustments


def apply_adjustments(scored_firm: dict, adjustments: dict) -> dict:
    """Attaches icp_score_adjusted / icp_priority_adjusted / icp_adjustment_multipliers
    to a firm already scored by icp_score.score_batch. Does NOT touch
    icp_score/icp_priority — those remain the original, unweighted call
    (see module docstring for why the adjusted score is advisory, not
    load-bearing, in this round)."""
    breakdown = scored_firm.get("icp_breakdown", {})
    adjusted_total = sum(
        breakdown.get(component, 0) * adjustments.get(component, 1.0)
        for component in COMPONENT_MAX_POINTS
    )
    adjusted_total = round(adjusted_total)

    if scored_firm.get("icp_priority") == "REJECT" and "HARD GATE" in " ".join(scored_firm.get("icp_reasons", [])):
        # The firm-size hard gate overrides weighted scoring entirely in
        # icp_score.py -- reweighting must respect the same override, or
        # a learned adjustment could make a hard-gated mid-size firm
        # LOOK qualified on paper, which would be actively misleading.
        adjusted_priority = "REJECT"
    elif adjusted_total >= PRIORITY_A_THRESHOLD:
        adjusted_priority = "A"
    elif adjusted_total >= PRIORITY_B_THRESHOLD:
        adjusted_priority = "B"
    else:
        adjusted_priority = "REJECT"

    return {
        **scored_firm,
        "icp_score_adjusted": adjusted_total,
        "icp_priority_adjusted": adjusted_priority,
        "icp_adjustment_multipliers": adjustments,
    }


def retrain_from_persisted_decisions(
    decisions_path: Path = DEFAULT_DECISIONS_PATH,
    adjustments_path: Path = DEFAULT_ADJUSTMENTS_PATH,
) -> dict:
    """The actual retrain step: reads every decision ever recorded via
    record_review_decision.py, relearns adjustments from scratch (not
    incrementally from the last saved adjustments -- simpler and
    reproducible: the same decision history always produces the same
    adjustments, regardless of how many times retrain has run before),
    and persists the result. Returns the new adjustments dict."""
    if not decisions_path.exists():
        adjustments = default_adjustments()
    else:
        decisions = json.loads(decisions_path.read_text())
        adjustments = learn_adjustments(decisions)
    save_adjustments(adjustments, adjustments_path)
    return adjustments
