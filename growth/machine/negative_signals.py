"""
negative_signals.py — #2: explicit disqualifiers, distinct from a low
ICP score.

icp_score.py already returns REJECT with reasons for firms that simply
don't score high enough. That's a *quantitative* miss (not enough
positive signal). This module is for the opposite case: a firm that
might otherwise score well but has a specific, named reason it should
NOT be contacted -- the two are meant to compose, not replace each
other. A firm can score 85 on fit and still get a negative signal (e.g.
it already has in-house counsel, or it explicitly doesn't accept
outbound solicitation) that overrides the score.

Each negative signal is a structured, reason-coded record -- not just
a string in a REJECT's reasons list -- so "why did the machine decide
not to contact this firm" is queryable and auditable on its own, the
same way icp_score's breakdown makes "why did it score 62" queryable.
"""
from __future__ import annotations

from dataclasses import dataclass, asdict

# Reason codes, not free text -- lets a dashboard/report count by code
# (#13: reason codes for every pipeline decision) instead of grep'ing
# prose strings that drift in wording over time.
REASON_CODES = {
    "HAS_IN_HOUSE_COUNSEL": "Firm/client already has in-house immigration counsel -- no gap to fill",
    "ALREADY_ENGAGED": "Firm is already a customer, in an active sales conversation, or was contacted before",
    "NO_SOLICITATION_POLICY": "Firm's public site explicitly states it does not accept unsolicited vendor outreach",
    "PRACTICE_AREA_MISMATCH": "Firm's real practice focus does not actually match the stated audience, despite surface keyword overlap",
    "SIZE_OUT_OF_BAND": "Firm size confirmed outside the target audience band (mirrors icp_score's hard gate, recorded here too for a unified negative-signal view)",
    "DEFUNCT_OR_UNREACHABLE": "Firm appears closed, merged, or has no working public contact path",
    "COMPETITOR_OR_CONFLICT": "Firm is itself a competing document-automation vendor, or has a disclosed conflict of interest",
}


@dataclass
class NegativeSignal:
    reason_code: str
    detail: str
    source: str | None = None  # where this was learned, if applicable

    def __post_init__(self):
        if self.reason_code not in REASON_CODES:
            raise ValueError(f"unknown reason_code '{self.reason_code}' -- must be one of {list(REASON_CODES)}")

    def as_dict(self) -> dict:
        return asdict(self)


def add_negative_signal(firm: dict, reason_code: str, detail: str, source: str | None = None) -> dict:
    """Returns a NEW firm dict with the negative signal appended (does
    not mutate the input) -- signals accumulate; a firm can have more
    than one over time (e.g. discovered once, later found to already
    be a customer)."""
    signal = NegativeSignal(reason_code=reason_code, detail=detail, source=source)
    existing = list(firm.get("negative_signals", []))
    existing.append(signal.as_dict())
    return {**firm, "negative_signals": existing}


def has_disqualifying_signal(firm: dict) -> bool:
    return bool(firm.get("negative_signals"))


def negative_signal_reason_codes(firm: dict) -> list[str]:
    return [s["reason_code"] for s in firm.get("negative_signals", [])]


def apply_negative_signal_gate(scored_firms: list[dict]) -> list[dict]:
    """Runs after icp_score.score_batch(): any firm carrying a negative
    signal is forced to REJECT regardless of its numeric score, same
    override relationship icp_score's own firm-size hard gate has to
    the weighted total. A firm rejected this way keeps its original
    icp_score/breakdown untouched (for audit purposes -- 'it would have
    scored well, but here's why we still said no') and gets an explicit
    icp_priority override plus the negative signal's reason codes
    appended to icp_reasons."""
    result = []
    for firm in scored_firms:
        if has_disqualifying_signal(firm):
            codes = negative_signal_reason_codes(firm)
            updated = {
                **firm,
                "icp_priority": "REJECT",
                "icp_reasons": [
                    *firm.get("icp_reasons", []),
                    f"NEGATIVE SIGNAL OVERRIDE: {', '.join(codes)} "
                    "(would-be score/priority preserved below for audit, but this firm is disqualified)",
                ],
                "would_be_priority_before_negative_signal": firm.get("icp_priority"),
            }
            result.append(updated)
        else:
            result.append(firm)
    return result
