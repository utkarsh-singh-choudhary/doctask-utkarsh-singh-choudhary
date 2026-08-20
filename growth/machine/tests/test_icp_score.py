"""
Tests for icp_score.py — the decision layer that gates discover/enrich
output before it ever reaches personalize().
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))
import outbound_machine as m
from icp_score import score_batch, score_firm

SOLO_FIRM_STRONG_SIGNAL = {
    "firm_name": "Solo RFE Firm",
    "practice_areas": ["RFE response", "O-1"],
    "firm_size": "solo",
    "public_signal": "Firm blog post about RFE turnaround and manual document rework.",
    "source_url": "https://example.com/blog",
}

MIDSIZE_FIRM_STRONG_SIGNAL = {
    "firm_name": "Goel & Anderson",
    "practice_areas": ["RFE and NOID response"],
    "firm_size": "mid-size (verified via team page)",
    "public_signal": "Firm's own practice page centers on resolving delayed cases and RFEs.",
    "source_url": "https://www.goellaw.com/problem-cases-rfes/",
}

WEAK_UNRELATED_FIRM = {
    "firm_name": "Unrelated Bakery Consulting",
    "practice_areas": ["Bakery consulting"],
    "firm_size": "unknown",
    "public_signal": "",
}


class TestScoreFirm:
    def test_strong_solo_firm_qualifies_priority_a_or_b(self):
        enriched = m.enrich(SOLO_FIRM_STRONG_SIGNAL)
        result = score_firm(enriched)
        assert result.qualifies()
        assert result.priority in ("A", "B")

    def test_known_midsize_mismatch_hard_gated_to_reject(self):
        enriched = m.enrich(MIDSIZE_FIRM_STRONG_SIGNAL)
        result = score_firm(enriched)
        # a strong pain signal alone must not be enough to qualify a real
        # size mismatch -- this is the exact failure mode that let Goel &
        # Anderson into the original 7-firm list without a gate. Firm size
        # is a hard gate: mid-size/large always rejects, regardless of how
        # high the raw point total would otherwise be.
        assert result.priority == "REJECT"
        assert not result.qualifies()
        assert any("HARD GATE" in r for r in result.reasons)

    def test_unrelated_off_topic_firm_rejects(self):
        enriched = m.enrich(WEAK_UNRELATED_FIRM)
        result = score_firm(enriched)
        assert result.priority == "REJECT"
        assert not result.qualifies()

    def test_reasons_are_never_empty(self):
        enriched = m.enrich(SOLO_FIRM_STRONG_SIGNAL)
        result = score_firm(enriched)
        assert len(result.reasons) == 5
        assert all(isinstance(r, str) and r for r in result.reasons)

    def test_score_is_deterministic(self):
        enriched = m.enrich(SOLO_FIRM_STRONG_SIGNAL)
        r1 = score_firm(enriched)
        r2 = score_firm(enriched)
        assert r1.score == r2.score
        assert r1.priority == r2.priority

    def test_score_bounded_0_to_100(self):
        for firm in (SOLO_FIRM_STRONG_SIGNAL, MIDSIZE_FIRM_STRONG_SIGNAL, WEAK_UNRELATED_FIRM):
            enriched = m.enrich(firm)
            result = score_firm(enriched)
            assert 0 <= result.score <= 100

    def test_missing_fields_do_not_crash(self):
        result = score_firm({"firm_name": "Bare Firm"})
        assert result.priority == "REJECT"
        assert result.score >= 0


class TestScoreBatch:
    def test_sorted_highest_first(self):
        firms = [m.enrich(f) for f in (WEAK_UNRELATED_FIRM, SOLO_FIRM_STRONG_SIGNAL, MIDSIZE_FIRM_STRONG_SIGNAL)]
        scored = score_batch(firms)
        scores = [f["icp_score"] for f in scored]
        assert scores == sorted(scores, reverse=True)

    def test_every_firm_gets_icp_fields_attached(self):
        firms = [m.enrich(SOLO_FIRM_STRONG_SIGNAL)]
        scored = score_batch(firms)
        assert "icp_score" in scored[0]
        assert "icp_priority" in scored[0]
        assert "icp_breakdown" in scored[0]
        assert "icp_reasons" in scored[0]

    def test_original_firm_fields_preserved(self):
        firms = [m.enrich(SOLO_FIRM_STRONG_SIGNAL)]
        scored = score_batch(firms)
        assert scored[0]["firm_name"] == SOLO_FIRM_STRONG_SIGNAL["firm_name"]
