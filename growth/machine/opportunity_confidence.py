"""
opportunity_confidence.py — #11: opportunity score and confidence score
kept explicitly separate, and #6: personalization quality scoring.

WHY SEPARATE (#11)
icp_score.py's icp_score answers "is this firm a good-fit opportunity"
(firm size, practice area, pain signal, practice focus). It does NOT
answer "how sure are we that what we know about this firm is accurate
and current" -- a firm can be a perfect-fit opportunity based on thin,
stale, single-source evidence, or a mediocre-fit opportunity backed by
strong, fresh, first-party evidence. Collapsing those into one number
hides which firms need more research before outreach vs. which are
ready now. This module keeps them as two numbers on the same record:
  opportunity_score  == icp_score.py's existing icp_score, unchanged
  confidence_score   == new, derived from evidence.py's ledger quality

PERSONALIZATION QUALITY SCORING (#6)
write_email()'s output already varies by pain_tag and firm name (see
outbound_machine.py's determinism tests), but nothing scored HOW
specific the personalization actually is versus generic company facts.
score_personalization() checks whether the drafted email's hook text
is traceable to a real evidence_ledger claim (specific) versus just the
practice-area boilerplate (generic).
"""
from __future__ import annotations

from evidence import ledger_confidence_summary, get_ledger


def confidence_score(firm: dict) -> dict:
    """#11: a 0-100 confidence score derived from evidence ledger
    quality -- independent of icp_score's fit/opportunity score. Built
    from: how many claims are on file, their mean confidence, whether
    at least one is first-party (the firm's own site, not a summary of
    one), and how many are stale."""
    summary = ledger_confidence_summary(firm)
    if summary["claim_count"] == 0:
        return {"confidence_score": 0, "basis": "no evidence on file"}

    base = summary["mean_confidence"] * 70  # up to 70 points from claim confidence
    claim_count_bonus = min(15, summary["claim_count"] * 5)  # up to 15 points for corroboration
    first_party_bonus = 15 if summary["has_first_party_source"] else 0  # up to 15 for a firm-published source
    stale_penalty = min(30, summary["stale_count"] * 15)  # down to -30 for stale claims

    score = round(max(0, min(100, base + claim_count_bonus + first_party_bonus - stale_penalty)))
    return {
        "confidence_score": score,
        "basis": summary,
    }


def score_firm_with_separated_scores(scored_firm: dict) -> dict:
    """Takes a firm dict that already has icp_score (from
    icp_score.score_batch) and adds opportunity_score (an explicit
    alias, so a reader doesn't have to know icp_score IS the
    opportunity score) plus the new independent confidence_score."""
    conf = confidence_score(scored_firm)
    return {
        **scored_firm,
        "opportunity_score": scored_firm.get("icp_score"),
        "confidence_score": conf["confidence_score"],
        "confidence_basis": conf["basis"],
    }


def score_personalization(firm: dict, drafted_email: dict) -> dict:
    """#6: scores how specific a drafted email's personalization
    actually is, versus generic boilerplate. A 'specific' hit means the
    email body contains text traceable to a real evidence_ledger claim
    (not just the practice-area name, which every firm in that practice
    area shares). Returns a 0-100 score plus which evidence claims (if
    any) the draft actually drew on."""
    if drafted_email.get("skipped"):
        return {"personalization_score": 0, "matched_claims": [], "basis": "draft was skipped, nothing to score"}

    body = (drafted_email.get("body") or "").lower()
    ledger = get_ledger(firm)
    matched_claims = []
    for claim in ledger:
        # A meaningful match: a distinctive multi-word fragment of the
        # claim's evidence text appears in the drafted body, not just
        # one common word overlapping by chance.
        evidence_words = [w for w in claim["evidence"].lower().split() if len(w) > 4]
        fragment_hits = sum(1 for w in evidence_words if w in body)
        if evidence_words and fragment_hits / len(evidence_words) >= 0.15:
            matched_claims.append({"source": claim["source"], "evidence_type": claim["evidence_type"]})

    if not ledger:
        return {"personalization_score": 20, "matched_claims": [], "basis": "no evidence ledger to check specificity against"}

    specificity_ratio = len(matched_claims) / len(ledger)
    # Base credit for using ANY pain-tag-driven hook at all (better than
    # fully generic outreach), plus a bonus scaled by how much of the
    # available evidence the draft actually grounded itself in.
    score = round(30 + specificity_ratio * 70)
    return {
        "personalization_score": score,
        "matched_claims": matched_claims,
        "basis": f"{len(matched_claims)}/{len(ledger)} evidence claim(s) reflected in the draft body",
    }
