"""
evidence.py — #3 (evidence ledger) and #10 (freshness checks).

WHY THIS EXISTS
Every firm record up to this point has carried exactly one loose claim:
public_signal + source_url. That conflates two different things -- "what
we're claiming" and "where that claim came from" -- into two flat string
fields with no way to say when it was checked, how sure we are, or what
kind of evidence it is (a firm's own published page reads very
differently from a third-party directory listing). A firm with three
separate claims (size, practice focus, pain signal) had no way to track
provenance per-claim; the whole record shared one public_signal string.

This module gives every claim about a firm its own ledger entry:
  source         -- where this came from (a URL, or a named directory/tool)
  evidence       -- the specific claim text, in the machine's own words
  date_verified  -- ISO date this was actually checked (not "today", the
                    date someone/something looked at the source)
  confidence     -- 0-1 float, how sure the machine is this evidence is
                    accurate and current
  evidence_type  -- 'firm_self_published' | 'third_party_directory' |
                    'ai_search_summary' | 'manual_research'

FRESHNESS (#10)
flag_stale_evidence() flags any claim whose date_verified is older than
a threshold (default 180 days) -- evidence about a firm's staffing or
practice focus can go stale even though the URL itself never changes.
Nothing here re-verifies automatically (that would need a live web
fetch on a schedule, out of scope for this offline machine); it flags
for a human/re-discovery pass to re-check.
"""
from __future__ import annotations

from dataclasses import dataclass, field, asdict
from datetime import datetime, timezone, date

VALID_EVIDENCE_TYPES = (
    "firm_self_published", "third_party_directory", "ai_search_summary", "manual_research",
)

DEFAULT_FRESHNESS_THRESHOLD_DAYS = 180


@dataclass
class EvidenceClaim:
    source: str
    evidence: str
    date_verified: str  # ISO date string, e.g. "2026-08-20"
    confidence: float
    evidence_type: str

    def __post_init__(self):
        if self.evidence_type not in VALID_EVIDENCE_TYPES:
            raise ValueError(f"evidence_type '{self.evidence_type}' not in {VALID_EVIDENCE_TYPES}")
        if not (0.0 <= self.confidence <= 1.0):
            raise ValueError(f"confidence {self.confidence} out of range [0,1]")
        # Validate the date parses -- fail loudly on a malformed date
        # rather than silently storing a string freshness checks can't use.
        date.fromisoformat(self.date_verified)

    def age_days(self, as_of: date | None = None) -> int:
        as_of = as_of or datetime.now(timezone.utc).date()
        return (as_of - date.fromisoformat(self.date_verified)).days

    def is_stale(self, threshold_days: int = DEFAULT_FRESHNESS_THRESHOLD_DAYS, as_of: date | None = None) -> bool:
        return self.age_days(as_of) > threshold_days

    def as_dict(self) -> dict:
        return asdict(self)


def build_ledger_from_legacy_fields(firm: dict, default_date: str | None = None) -> list[dict]:
    """Migrates a firm's existing loose public_signal/source_url pair
    into a one-entry ledger -- for records discovered/authored before
    this round, which never had per-claim provenance. default_date
    defaults to today (an honest 'we don't actually know when this was
    first verified' marker for legacy records; NOT backdated to look
    older or fresher than it is)."""
    signal = firm.get("public_signal")
    if not signal:
        return []
    verified_date = default_date or datetime.now(timezone.utc).date().isoformat()
    evidence_type = "firm_self_published" if firm.get("source_url") else "manual_research"
    confidence = 0.75 if firm.get("source_url") else 0.4
    claim = EvidenceClaim(
        source=firm.get("source_url") or "unspecified (pre-ledger record, no source_url on file)",
        evidence=signal,
        date_verified=verified_date,
        confidence=confidence,
        evidence_type=evidence_type,
    )
    return [claim.as_dict()]


def get_ledger(firm: dict) -> list[dict]:
    """Returns the firm's evidence ledger, building one from legacy
    fields on the fly if the firm predates this round and has no
    'evidence_ledger' key yet -- so every firm has SOME ledger to check
    freshness/confidence against, rather than silently having none."""
    if "evidence_ledger" in firm and firm["evidence_ledger"]:
        return firm["evidence_ledger"]
    return build_ledger_from_legacy_fields(firm)


def flag_stale_evidence(firm: dict, threshold_days: int = DEFAULT_FRESHNESS_THRESHOLD_DAYS) -> list[dict]:
    """Returns the subset of a firm's ledger entries that are stale --
    empty list means every claim about this firm was verified within
    the threshold (or the firm has no ledger at all, in which case
    there's nothing to flag, not a false 'all fresh')."""
    stale = []
    for entry in get_ledger(firm):
        claim = EvidenceClaim(**entry)
        if claim.is_stale(threshold_days):
            stale.append({**entry, "age_days": claim.age_days()})
    return stale


def ledger_confidence_summary(firm: dict) -> dict:
    """Aggregates a firm's ledger into a single confidence read-out --
    used by opportunity_score.py's separate confidence_score (#11),
    since 'how good is our evidence' is a distinct question from 'is
    this a good-fit opportunity'."""
    ledger = get_ledger(firm)
    if not ledger:
        return {"claim_count": 0, "mean_confidence": 0.0, "has_first_party_source": False, "stale_count": 0}
    confidences = [entry["confidence"] for entry in ledger]
    stale = flag_stale_evidence(firm)
    return {
        "claim_count": len(ledger),
        "mean_confidence": round(sum(confidences) / len(confidences), 3),
        "has_first_party_source": any(e["evidence_type"] == "firm_self_published" for e in ledger),
        "stale_count": len(stale),
    }
