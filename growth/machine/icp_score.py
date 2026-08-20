"""
icp_score.py — the decision layer: turns a discovered/enriched firm record
into a numeric ICP fit score and a qualify/reject call.

WHY THIS EXISTS
Everything upstream of this file (discover.py, enrich()) answers "did I find
a firm that mentions immigration paperwork." That is not the same question
as "is this firm actually inside our stated audience, worth spending a
human's attention on." Without an explicit scoring/gating step, a mid-size
firm with a strong pain signal (see: the Goel & Anderson case in
real_prospects_batch.json) looks identical to a true 2-8 attorney boutique
in every downstream step. That's a real gap: the audience definition in
notes/audience.md becomes a paragraph of prose nobody actually checks
against, instead of a rule the machine enforces.

SCORING MODEL (0-100, weights sum to 100)
  firm_size_fit        30   solo/boutique/2-8 attorneys = full credit;
                             mid-size or unknown = partial/zero
  practice_area_fit    25   RFE-heavy / document-heavy practice areas
                             (RFE, NOID, O-1, EB-1/NIW, I-140, H-1B) present
  pain_signal_strength 20   enrich()'s pain_tags: a specific tag beats
                             "unclassified"
  public_evidence_fit  15   there's an actual public_signal string, ideally
                             backed by a source_url (discovered records have
                             one; hand-authored synthetic firms may not)
  practice_focus_fit   10   immigration is a named practice area at all
                             (guards against an off-topic record slipping in)

THRESHOLDS
  >= 70  QUALIFY  (Priority A)
  50-69  QUALIFY  (Priority B) -- worth a look, weaker fit
  < 50   REJECT

This mirrors the discipline already in this repo (never invent a claim the
machine can't support): a REJECT is not silently dropped, it's returned with
the score and the specific reasons, so a human reviewer can see exactly why
and override it if they disagree.
"""

from __future__ import annotations

from dataclasses import dataclass, field

SOLO_BOUTIQUE_SIZE_HINTS = ["solo", "boutique", "sole practitioner"]
MID_LARGE_SIZE_HINTS = [
    "mid-size", "mid size", "large", "nationwide", "national firm",
    "multiple offices", "regional",
]

STRONG_PRACTICE_AREA_HINTS = [
    "rfe", "noid", "o-1", "o1", "eb-1", "eb1", "niw", "i-140", "i140",
    "h-1b", "h1b", "extraordinary ability", "petition",
]

PRIORITY_A_THRESHOLD = 70
PRIORITY_B_THRESHOLD = 50


@dataclass
class ICPScoreResult:
    firm_name: str
    score: int
    priority: str  # "A", "B", or "REJECT"
    breakdown: dict = field(default_factory=dict)
    reasons: list = field(default_factory=list)

    def qualifies(self) -> bool:
        return self.priority in ("A", "B")

    def as_dict(self) -> dict:
        return {
            "firm_name": self.firm_name,
            "icp_score": self.score,
            "icp_priority": self.priority,
            "icp_breakdown": self.breakdown,
            "icp_reasons": self.reasons,
        }


def _score_firm_size(firm: dict) -> tuple[int, str]:
    size = str(firm.get("firm_size", "")).lower()
    if any(hint in size for hint in MID_LARGE_SIZE_HINTS):
        return 5, f"firm_size '{firm.get('firm_size')}' reads mid-size/large, not solo/boutique"
    if any(hint in size for hint in SOLO_BOUTIQUE_SIZE_HINTS):
        return 30, f"firm_size '{firm.get('firm_size')}' matches solo/boutique target"
    if not size or size in ("unknown", "unknown (discovered record — role not yet researched)"):
        return 12, "firm_size not yet verified — partial credit only"
    return 18, f"firm_size '{firm.get('firm_size')}' unclear, given partial credit"


def _score_practice_area_fit(firm: dict) -> tuple[int, str]:
    areas = firm.get("practice_areas") or []
    if isinstance(areas, str):
        areas = [areas]
    joined = " ".join(areas).lower()
    hits = [h for h in STRONG_PRACTICE_AREA_HINTS if h in joined]
    if not hits:
        return 5, "no RFE/document-heavy practice-area signal found"
    score = min(25, 10 + 5 * len(hits))
    return score, f"practice areas match document-heavy signals: {', '.join(sorted(set(hits)))}"


def _score_pain_signal(firm: dict) -> tuple[int, str]:
    tags = firm.get("pain_tags") or []
    if not tags or tags == ["unclassified"]:
        return 5, "no specific pain tag matched (unclassified)"
    return 20, f"specific pain tag(s) matched: {', '.join(tags)}"


def _score_public_evidence(firm: dict) -> tuple[int, str]:
    signal = firm.get("public_signal") or ""
    source_url = firm.get("source_url")
    if signal and source_url:
        return 15, "public_signal present with a source_url citation"
    if signal:
        return 9, "public_signal present but no source_url citation"
    return 0, "no public_signal text found"


def _score_practice_focus(firm: dict) -> tuple[int, str]:
    areas = firm.get("practice_areas") or []
    if isinstance(areas, str):
        areas = [areas]
    joined = " ".join(areas).lower()
    if "immigrat" in joined or any(h in joined for h in STRONG_PRACTICE_AREA_HINTS):
        return 10, "immigration practice focus confirmed"
    return 0, "no immigration practice focus found in practice_areas"


def score_firm(firm: dict) -> ICPScoreResult:
    """Scores one already-enriched firm dict (i.e. after enrich() has run
    and attached pain_tags). Pure function, no I/O, fully deterministic —
    same input always produces the same score.

    Firm-size fit is a HARD GATE, not just a weighted component. The
    audience this machine targets is explicitly 2-8 attorney solo/boutique
    firms (see notes/audience.md) -- a mid-size or large firm is out of
    audience by definition, no matter how strong its pain signal reads.
    Without this, a firm with a loud RFE-heavy public signal but a 10+
    attorney team can out-score a quiet true-fit boutique on raw points,
    which is exactly the failure that let a known mismatch (Goel &
    Anderson, see data/real_prospects_methodology.md) sit unflagged in the
    first hand-built prospect list. A strong pain signal on an out-of-band
    firm is still recorded in the breakdown/reasons for a human to see --
    it's just never enough, alone, to qualify."""
    breakdown = {}
    reasons = []

    is_hard_size_mismatch = str(firm.get("firm_size", "")).lower()
    is_hard_size_mismatch = any(hint in is_hard_size_mismatch for hint in MID_LARGE_SIZE_HINTS)

    for label, fn in [
        ("firm_size_fit", _score_firm_size),
        ("practice_area_fit", _score_practice_area_fit),
        ("pain_signal_strength", _score_pain_signal),
        ("public_evidence_fit", _score_public_evidence),
        ("practice_focus_fit", _score_practice_focus),
    ]:
        pts, reason = fn(firm)
        breakdown[label] = pts
        reasons.append(reason)

    total = sum(breakdown.values())

    if is_hard_size_mismatch:
        priority = "REJECT"
        reasons.append(
            "HARD GATE: firm size reads mid-size/large -- out of audience by "
            "definition (target is 2-8 attorney solo/boutique firms), "
            "regardless of how strong other signals score"
        )
    elif total >= PRIORITY_A_THRESHOLD:
        priority = "A"
    elif total >= PRIORITY_B_THRESHOLD:
        priority = "B"
    else:
        priority = "REJECT"

    return ICPScoreResult(
        firm_name=firm.get("firm_name", "UNKNOWN"),
        score=total,
        priority=priority,
        breakdown=breakdown,
        reasons=reasons,
    )


def score_batch(firms: list) -> list:
    """Scores every firm, returns the list in-place-augmented (each dict
    gets icp_score/icp_priority/icp_breakdown/icp_reasons merged in) sorted
    highest-score-first — highest-fit prospects surface first for a human
    reviewer without them having to re-sort anything."""
    scored = []
    for firm in firms:
        result = score_firm(firm)
        merged = {**firm, **result.as_dict()}
        scored.append(merged)
    scored.sort(key=lambda f: f["icp_score"], reverse=True)
    return scored
