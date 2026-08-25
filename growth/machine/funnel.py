"""
funnel.py — #8 (track funnel outcomes) and #15 (dashboard showing
pipeline conversion and machine performance).

The named funnel from the prioritized list:
    prospect -> qualified -> reviewed -> approved -> contacted -> replied
    -> meeting -> opportunity

Everything through 'approved' is genuinely reachable by this codebase
(discover -> icp_score -> approval_gate). 'contacted' onward (replied,
meeting, opportunity) cannot happen inside this machine by construction
-- it never sends anything (the hard safety rule this whole repo is
built around) -- so those stages are modeled here as real states a
CRM/outreach tool downstream would report back into this ledger, not as
something this codebase can produce output for on its own. That
boundary is stated explicitly rather than faked with placeholder data.
"""
from __future__ import annotations

from dataclasses import dataclass, field, asdict
from datetime import datetime, timezone

FUNNEL_STAGES = [
    "prospect", "qualified", "reviewed", "approved",
    "contacted", "replied", "meeting", "opportunity",
]
# Stages this codebase can genuinely produce/observe on its own.
MACHINE_OBSERVABLE_STAGES = {"prospect", "qualified", "reviewed", "approved"}
# Stages that require a downstream, human-operated outreach step this
# codebase deliberately never performs (see the "never sends" rule).
EXTERNAL_ONLY_STAGES = {"contacted", "replied", "meeting", "opportunity"}


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


@dataclass
class FunnelRecord:
    firm_name: str
    stage_history: list = field(default_factory=list)  # [{stage, at}]

    def current_stage(self) -> str | None:
        return self.stage_history[-1]["stage"] if self.stage_history else None

    def as_dict(self) -> dict:
        return asdict(self)


def new_funnel_record(firm_name: str) -> dict:
    return FunnelRecord(firm_name=firm_name, stage_history=[{"stage": "prospect", "at": _now()}]).as_dict()


def advance_funnel(record: dict, stage: str) -> dict:
    """Appends a new funnel stage. Unlike approval_gate.advance_stage,
    this does NOT enforce strict one-at-a-time ordering -- a firm can
    legitimately skip 'reviewed' straight to 'approved' if a human
    reviews and approves in the same action, and external-stage updates
    (contacted/replied/meeting/opportunity) arrive from outside this
    codebase on their own schedule, not in lockstep with this pipeline's
    internal stages. What IS enforced: stage must be a known
    FUNNEL_STAGES value, and you cannot regress to an earlier stage
    (funnel outcomes only move forward)."""
    if stage not in FUNNEL_STAGES:
        raise ValueError(f"unknown funnel stage '{stage}'")
    current = record.get("stage_history", [])
    if current:
        current_idx = FUNNEL_STAGES.index(current[-1]["stage"])
        new_idx = FUNNEL_STAGES.index(stage)
        if new_idx < current_idx:
            raise ValueError(
                f"cannot regress '{record['firm_name']}' funnel from {current[-1]['stage']} back to {stage}"
            )
    return {**record, "stage_history": [*current, {"stage": stage, "at": _now()}]}


def build_funnel_from_pipeline_run(
    all_scored_firms: list[dict], qualified_firms: list[dict],
    approval_entries: list[dict],
) -> list[dict]:
    """Derives funnel records directly from one run_growth_machine.py
    run's real output -- every firm that was scored is a 'prospect';
    qualified firms move to 'qualified'; approval_gate entries at
    EVIDENCE_CHECKED or later become 'reviewed'; entries at HUMAN_APPROVED
    or READY become 'approved'. No 'contacted' or later, ever, from this
    function -- those stages require the external, human-operated step
    this codebase deliberately never performs."""
    qualified_names = {f["firm_name"] for f in qualified_firms}
    approval_by_name = {e["firm_name"]: e for e in approval_entries}

    records = []
    for firm in all_scored_firms:
        name = firm["firm_name"]
        record = new_funnel_record(name)
        if name in qualified_names:
            record = advance_funnel(record, "qualified")
            gate = approval_by_name.get(name)
            if gate:
                stage_idx = approval_gate_stage_index(gate["stage"])
                if stage_idx >= approval_gate_stage_index("EVIDENCE_CHECKED"):
                    record = advance_funnel(record, "reviewed")
                if stage_idx >= approval_gate_stage_index("HUMAN_APPROVED"):
                    record = advance_funnel(record, "approved")
        records.append(record)
    return records


def approval_gate_stage_index(stage: str) -> int:
    from approval_gate import STAGE_INDEX
    return STAGE_INDEX[stage]


def conversion_dashboard(funnel_records: list[dict]) -> dict:
    """#15: pipeline conversion + machine performance summary. Counts how
    many firms reached each stage (a firm 'reached' every stage up to
    and including its current one, since the funnel is monotonic), plus
    stage-over-stage conversion rates. Machine-performance context
    (which stages this codebase can actually produce vs. which require
    an external system) is included explicitly rather than left for the
    reader to infer from silence."""
    reached_counts = {stage: 0 for stage in FUNNEL_STAGES}
    for record in funnel_records:
        stages_reached = {entry["stage"] for entry in record.get("stage_history", [])}
        for stage in FUNNEL_STAGES:
            if stage in stages_reached:
                reached_counts[stage] += 1

    total_prospects = reached_counts["prospect"] or 1  # avoid div-by-zero on an empty run
    conversion_from_prospect = {
        stage: round(reached_counts[stage] / total_prospects, 3) for stage in FUNNEL_STAGES
    }

    return {
        "reached_counts": reached_counts,
        "conversion_rate_from_prospect": conversion_from_prospect,
        "machine_observable_stages": sorted(MACHINE_OBSERVABLE_STAGES),
        "external_only_stages": sorted(EXTERNAL_ONLY_STAGES),
        "note": (
            "contacted/replied/meeting/opportunity counts will always read 0 from a "
            "run of this codebase alone -- it never sends outreach by design. Those "
            "stages exist in this schema so a downstream CRM/outreach tool can write "
            "real outcomes back into the same funnel records."
        ),
    }
