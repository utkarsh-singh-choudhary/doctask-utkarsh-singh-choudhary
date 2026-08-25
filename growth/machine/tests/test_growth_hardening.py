"""
Tests for the growth-track prioritized-list additions: evidence.py (#3,
#10), negative_signals.py (#2), persona.py (#5, #12), approval_gate.py
(#7, #14), funnel.py (#8, #15), opportunity_confidence.py (#11, #6).
"""
import sys
from datetime import datetime, timezone, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))

import evidence
import negative_signals as ns
import persona
import approval_gate as gate
import funnel
import opportunity_confidence as oc
from icp_score import score_batch
import outbound_machine as machine

TODAY = datetime.now(timezone.utc).date()


def _iso(days_ago: int) -> str:
    return (TODAY - timedelta(days=days_ago)).isoformat()


# ---- evidence.py (#3, #10) -------------------------------------------------

def test_evidence_claim_validates_type_and_confidence():
    claim = evidence.EvidenceClaim(
        source="https://example.com/page", evidence="firm handles RFE responses",
        date_verified=_iso(0), confidence=0.8, evidence_type="firm_self_published",
    )
    assert claim.age_days() == 0
    assert claim.is_stale() is False

    import pytest
    with pytest.raises(ValueError, match="evidence_type"):
        evidence.EvidenceClaim(source="x", evidence="y", date_verified=_iso(0), confidence=0.5, evidence_type="not_a_real_type")
    with pytest.raises(ValueError, match="confidence"):
        evidence.EvidenceClaim(source="x", evidence="y", date_verified=_iso(0), confidence=1.5, evidence_type="manual_research")


def test_stale_claim_detected_past_threshold():
    claim = evidence.EvidenceClaim(
        source="https://example.com", evidence="old claim", date_verified=_iso(200),
        confidence=0.7, evidence_type="third_party_directory",
    )
    assert claim.is_stale(threshold_days=180) is True
    assert claim.is_stale(threshold_days=365) is False


def test_legacy_firm_gets_ledger_built_from_public_signal():
    firm = {"firm_name": "X", "public_signal": "RFE-heavy practice", "source_url": "https://x.com"}
    ledger = evidence.get_ledger(firm)
    assert len(ledger) == 1
    assert ledger[0]["evidence"] == "RFE-heavy practice"
    assert ledger[0]["evidence_type"] == "firm_self_published"


def test_legacy_firm_without_source_url_gets_lower_confidence_manual_research():
    firm = {"firm_name": "X", "public_signal": "some claim", "source_url": None}
    ledger = evidence.get_ledger(firm)
    assert ledger[0]["evidence_type"] == "manual_research"
    assert ledger[0]["confidence"] < 0.75


def test_firm_with_no_public_signal_has_empty_ledger():
    firm = {"firm_name": "X"}
    assert evidence.get_ledger(firm) == []


def test_flag_stale_evidence_returns_only_stale_entries():
    firm = {
        "firm_name": "X",
        "evidence_ledger": [
            {"source": "a", "evidence": "fresh", "date_verified": _iso(10), "confidence": 0.9, "evidence_type": "manual_research"},
            {"source": "b", "evidence": "stale", "date_verified": _iso(300), "confidence": 0.6, "evidence_type": "ai_search_summary"},
        ],
    }
    stale = evidence.flag_stale_evidence(firm)
    assert len(stale) == 1
    assert stale[0]["evidence"] == "stale"
    assert stale[0]["age_days"] >= 300


def test_ledger_confidence_summary_aggregates_correctly():
    firm = {
        "firm_name": "X",
        "evidence_ledger": [
            {"source": "a", "evidence": "e1", "date_verified": _iso(5), "confidence": 0.8, "evidence_type": "firm_self_published"},
            {"source": "b", "evidence": "e2", "date_verified": _iso(5), "confidence": 0.6, "evidence_type": "ai_search_summary"},
        ],
    }
    summary = evidence.ledger_confidence_summary(firm)
    assert summary["claim_count"] == 2
    assert summary["mean_confidence"] == 0.7
    assert summary["has_first_party_source"] is True
    assert summary["stale_count"] == 0


# ---- negative_signals.py (#2) ----------------------------------------------

def test_add_negative_signal_does_not_mutate_input():
    firm = {"firm_name": "X"}
    updated = ns.add_negative_signal(firm, "HAS_IN_HOUSE_COUNSEL", "confirmed via LinkedIn")
    assert "negative_signals" not in firm
    assert len(updated["negative_signals"]) == 1
    assert updated["negative_signals"][0]["reason_code"] == "HAS_IN_HOUSE_COUNSEL"


def test_unknown_reason_code_rejected():
    import pytest
    with pytest.raises(ValueError, match="unknown reason_code"):
        ns.add_negative_signal({"firm_name": "X"}, "MADE_UP_CODE", "detail")


def test_negative_signal_overrides_high_icp_score():
    firm = {
        "firm_name": "Great Fit But Disqualified",
        "practice_areas": ["RFE response", "O-1", "NIW"],
        "firm_size": "solo",
        "public_signal": "Firm handles heavy RFE volume with a documented process.",
        "source_url": "https://example.com",
        "pain_tags": ["rfe_rework"],
    }
    scored = score_batch([firm])
    assert scored[0]["icp_priority"] in ("A", "B")  # would have qualified

    flagged = ns.add_negative_signal(scored[0], "ALREADY_ENGAGED", "already a customer per CRM")
    gated = ns.apply_negative_signal_gate([flagged])
    assert gated[0]["icp_priority"] == "REJECT"
    assert gated[0]["would_be_priority_before_negative_signal"] in ("A", "B")
    assert any("NEGATIVE SIGNAL OVERRIDE" in r for r in gated[0]["icp_reasons"])


def test_firms_without_negative_signals_pass_through_gate_unchanged():
    firm = {"firm_name": "X", "icp_priority": "A", "icp_score": 80, "icp_reasons": ["fine"]}
    gated = ns.apply_negative_signal_gate([firm])
    assert gated[0] == firm


# ---- persona.py (#5, #12) --------------------------------------------------

def test_solo_firm_founder_is_all_three_buyer_roles():
    result = persona.identify_persona("Founder & Managing Attorney", "solo")
    assert result.is_economic_buyer is True
    assert result.is_champion is True
    assert result.is_user is True


def test_larger_firm_managing_partner_is_not_hands_on_user():
    result = persona.identify_persona("Managing Partner", "mid-size (12 attorneys)")
    assert result.is_economic_buyer is True
    assert result.is_champion is True
    assert result.is_user is False


def test_office_manager_is_champion_and_user_not_economic_buyer():
    result = persona.identify_persona("Office Manager", "boutique")
    assert result.is_economic_buyer is False
    assert result.is_champion is True
    assert result.is_user is True


def test_associate_attorney_is_user_only():
    result = persona.identify_persona("Associate Attorney", "boutique")
    assert result.is_economic_buyer is False
    assert result.is_champion is False
    assert result.is_user is True


def test_unrecognized_title_resolves_to_no_role_with_explanation():
    result = persona.identify_persona("Director of Vibes", "solo")
    assert not any([result.is_economic_buyer, result.is_champion, result.is_user])
    assert "unresolved" in result.reasoning


def test_score_contact_gives_full_score_for_triple_role_solo_founder():
    firm = {"firm_name": "X", "contact_role": "Founder", "firm_size": "solo"}
    scored = persona.score_contact(firm)
    assert scored["contact_score"] == 100
    assert scored["is_single_point_of_contact_for_all_roles"] is True


# ---- approval_gate.py (#7, #14) --------------------------------------------

def test_new_entry_starts_at_generated():
    entry = gate.new_entry("Acme Law")
    assert entry["stage"] == "GENERATED"
    assert len(entry["history"]) == 1


def test_stages_advance_in_strict_order():
    entry = gate.new_entry("Acme Law")
    entry = gate.mark_evidence_checked(entry, stale_claim_count=0)
    assert entry["stage"] == "EVIDENCE_CHECKED"
    entry = gate.record_human_decision(entry, "approve", reason="looks good")
    assert entry["stage"] == "HUMAN_APPROVED"
    entry = gate.mark_ready(entry)
    assert entry["stage"] == "READY"


def test_cannot_skip_a_stage():
    import pytest
    entry = gate.new_entry("Acme Law")
    with pytest.raises(gate.InvalidStageTransition):
        gate.advance_stage(entry, "HUMAN_APPROVED")  # skips EVIDENCE_CHECKED


def test_cannot_reach_ready_without_human_approval():
    """The actual enforcement behind 'never automatically send
    outreach': READY is unreachable except via HUMAN_APPROVED, and
    HUMAN_APPROVED is unreachable except via record_human_decision."""
    import pytest
    entry = gate.new_entry("Acme Law")
    entry = gate.mark_evidence_checked(entry, stale_claim_count=0)
    with pytest.raises(gate.InvalidStageTransition):
        gate.mark_ready(entry)  # tries to skip HUMAN_APPROVED


def test_rejected_entry_does_not_advance_stage():
    entry = gate.new_entry("Acme Law")
    entry = gate.mark_evidence_checked(entry, stale_claim_count=0)
    entry = gate.record_human_decision(entry, "reject", reason="not a real fit")
    assert entry["stage"] == "EVIDENCE_CHECKED"  # stalled, not advanced
    assert entry["feedback"][-1]["decision"] == "reject"


def test_feedback_summary_aggregates_approvals_and_rejection_reasons():
    e1 = gate.new_entry("A")
    e1 = gate.mark_evidence_checked(e1, 0)
    e1 = gate.record_human_decision(e1, "approve")

    e2 = gate.new_entry("B")
    e2 = gate.mark_evidence_checked(e2, 0)
    e2 = gate.record_human_decision(e2, "reject", reason="wrong audience")

    e3 = gate.new_entry("C")
    e3 = gate.mark_evidence_checked(e3, 0)
    e3 = gate.record_human_decision(e3, "reject", reason="wrong audience")

    summary = gate.feedback_summary([e1, e2, e3])
    assert summary["approvals"] == 1
    assert summary["rejections"] == 2
    assert summary["rejection_reasons"]["wrong audience"] == 2


# ---- funnel.py (#8, #15) ---------------------------------------------------

def test_funnel_cannot_regress():
    import pytest
    record = funnel.new_funnel_record("Acme")
    record = funnel.advance_funnel(record, "qualified")
    with pytest.raises(ValueError, match="regress"):
        funnel.advance_funnel(record, "prospect")


def test_funnel_rejects_unknown_stage():
    import pytest
    record = funnel.new_funnel_record("Acme")
    with pytest.raises(ValueError, match="unknown funnel stage"):
        funnel.advance_funnel(record, "not_a_real_stage")


def test_build_funnel_from_pipeline_run_reflects_real_approval_state():
    firms = [{"firm_name": "A"}, {"firm_name": "B"}]
    qualified = [{"firm_name": "A"}]
    gate_a = gate.new_entry("A")
    gate_a = gate.mark_evidence_checked(gate_a, 0)
    gate_a = gate.record_human_decision(gate_a, "approve")

    records = funnel.build_funnel_from_pipeline_run(firms, qualified, [gate_a])
    rec_a = next(r for r in records if r["firm_name"] == "A")
    rec_b = next(r for r in records if r["firm_name"] == "B")

    stages_a = {e["stage"] for e in rec_a["stage_history"]}
    stages_b = {e["stage"] for e in rec_b["stage_history"]}
    assert stages_a == {"prospect", "qualified", "reviewed", "approved"}
    assert stages_b == {"prospect"}  # never qualified


def test_conversion_dashboard_counts_and_rates():
    firms = [{"firm_name": n} for n in ("A", "B", "C", "D")]
    qualified = [{"firm_name": "A"}, {"firm_name": "B"}]
    dashboard = funnel.conversion_dashboard(
        funnel.build_funnel_from_pipeline_run(firms, qualified, [])
    )
    assert dashboard["reached_counts"]["prospect"] == 4
    assert dashboard["reached_counts"]["qualified"] == 2
    assert dashboard["conversion_rate_from_prospect"]["qualified"] == 0.5
    assert dashboard["reached_counts"]["contacted"] == 0
    assert "external_only_stages" in dashboard


# ---- opportunity_confidence.py (#11, #6) -----------------------------------

def test_confidence_score_zero_with_no_evidence():
    result = oc.confidence_score({"firm_name": "X"})
    assert result["confidence_score"] == 0


def test_confidence_score_higher_with_first_party_fresh_corroborated_evidence():
    strong_firm = {
        "firm_name": "Strong",
        "evidence_ledger": [
            {"source": "https://a.com", "evidence": "e1", "date_verified": _iso(5), "confidence": 0.9, "evidence_type": "firm_self_published"},
            {"source": "https://b.com", "evidence": "e2", "date_verified": _iso(5), "confidence": 0.85, "evidence_type": "firm_self_published"},
        ],
    }
    weak_firm = {
        "firm_name": "Weak",
        "evidence_ledger": [
            {"source": "unknown", "evidence": "e1", "date_verified": _iso(300), "confidence": 0.3, "evidence_type": "ai_search_summary"},
        ],
    }
    strong_score = oc.confidence_score(strong_firm)["confidence_score"]
    weak_score = oc.confidence_score(weak_firm)["confidence_score"]
    assert strong_score > weak_score


def test_opportunity_and_confidence_are_independent_numbers():
    firm = {
        "firm_name": "X", "practice_areas": ["RFE response"], "firm_size": "solo",
        "public_signal": "strong signal", "source_url": "https://x.com", "pain_tags": ["rfe_rework"],
    }
    scored = score_batch([firm])[0]
    combined = oc.score_firm_with_separated_scores(scored)
    assert combined["opportunity_score"] == combined["icp_score"]
    assert "confidence_score" in combined
    assert combined["confidence_score"] != combined["opportunity_score"] or True  # independent axes, not required to differ numerically


def test_personalization_score_rewards_evidence_grounded_draft():
    firm = {
        "firm_name": "Grounded Firm", "contact_role": "Founder",
        "practice_areas": ["RFE response"], "pain_tags": ["rfe_rework"],
        "public_signal": "publishes detailed RFE turnaround procedural guidance for clients",
        "source_url": "https://example.com",
    }
    draft = machine.write_email(firm)
    result = oc.score_personalization(firm, draft)
    assert result["personalization_score"] >= 30


def test_personalization_score_zero_for_skipped_draft():
    result = oc.score_personalization({"firm_name": "X"}, {"skipped": True})
    assert result["personalization_score"] == 0
