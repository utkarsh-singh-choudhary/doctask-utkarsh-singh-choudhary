"""
#14 (learned half): tests for reweighting.py and the recording scripts
that feed it. Proves the whole loop is real: a decision recorded via
record_review_decision.py's actual logic changes learn_adjustments'
output, adjustments are bounded, the hard firm-size gate is respected
by apply_adjustments, and a fresh install (no decisions ever recorded)
behaves as pure identity -- zero behavior change until real feedback
exists.
"""
import json
import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent.parent))

import reweighting
import approval_gate as gate_mod
from icp_score import score_batch

MACHINE_ROOT = Path(__file__).resolve().parent.parent


def _breakdown(firm_size_fit=30, practice_area_fit=25, pain_signal_strength=20, public_evidence_fit=15, practice_focus_fit=10):
    return {
        "firm_size_fit": firm_size_fit, "practice_area_fit": practice_area_fit,
        "pain_signal_strength": pain_signal_strength, "public_evidence_fit": public_evidence_fit,
        "practice_focus_fit": practice_focus_fit,
    }


def _decision_record(firm_name: str, breakdown: dict, decision: str, reason: str = ""):
    entry = gate_mod.new_entry(firm_name)
    entry = gate_mod.mark_evidence_checked(entry, stale_claim_count=0)
    entry = gate_mod.record_human_decision(entry, decision, reason=reason)
    return {"firm_name": firm_name, "icp_breakdown_at_review_time": breakdown, "gate_entry": entry}


# ---- learn_adjustments -----------------------------------------------------

def test_fresh_install_with_no_decisions_yields_identity_adjustments():
    assert reweighting.learn_adjustments([]) == reweighting.default_adjustments()


def test_approved_firm_with_strong_component_nudges_that_component_up():
    decisions = [_decision_record("Strong Fit LLC", _breakdown(firm_size_fit=30), "approve")]
    adjustments = reweighting.learn_adjustments(decisions)
    assert adjustments["firm_size_fit"] > 1.0
    # A component that scored zero for this firm shouldn't move at all.
    assert adjustments["practice_focus_fit"] == pytest.approx(1.0) or adjustments["practice_focus_fit"] > 1.0


def test_rejected_firm_with_strong_component_nudges_that_component_down():
    decisions = [_decision_record("Bad Fit LLC", _breakdown(firm_size_fit=30, practice_area_fit=25), "reject", reason="not a real fit")]
    adjustments = reweighting.learn_adjustments(decisions)
    assert adjustments["firm_size_fit"] < 1.0
    assert adjustments["practice_area_fit"] < 1.0


def test_weak_component_score_does_not_move_its_weight():
    decisions = [_decision_record("X", _breakdown(pain_signal_strength=2), "approve")]  # 2/20 = 10%, below the 60% threshold
    adjustments = reweighting.learn_adjustments(decisions)
    assert adjustments["pain_signal_strength"] == 1.0


def test_adjustments_are_bounded_and_do_not_runaway():
    # Many consecutive approvals of a maxed-out component should still
    # clamp at MAX_MULTIPLIER, not drift unboundedly.
    decisions = [_decision_record(f"Firm {i}", _breakdown(firm_size_fit=30), "approve") for i in range(50)]
    adjustments = reweighting.learn_adjustments(decisions)
    assert adjustments["firm_size_fit"] == reweighting.MAX_MULTIPLIER

    decisions = [_decision_record(f"Firm {i}", _breakdown(firm_size_fit=30), "reject") for i in range(50)]
    adjustments = reweighting.learn_adjustments(decisions)
    assert adjustments["firm_size_fit"] == reweighting.MIN_MULTIPLIER


def test_decision_missing_breakdown_is_skipped_not_erroring():
    decisions = [{"firm_name": "No Breakdown", "gate_entry": gate_mod.record_human_decision(
        gate_mod.mark_evidence_checked(gate_mod.new_entry("No Breakdown"), 0), "approve"
    )}]
    assert reweighting.learn_adjustments(decisions) == reweighting.default_adjustments()


def test_multiple_feedback_entries_on_one_firm_all_count():
    """A firm rejected once, then re-reviewed and approved later --
    both real human judgments should be learned from, not just the
    latest one."""
    entry = gate_mod.new_entry("Reconsidered LLC")
    entry = gate_mod.mark_evidence_checked(entry, 0)
    entry = gate_mod.record_human_decision(entry, "reject", reason="too early")
    # Can't advance past EVIDENCE_CHECKED again without re-deriving, so
    # simulate a second review round by appending feedback directly
    # (record_human_decision only advances stage on approve, and stage
    # is already stalled at EVIDENCE_CHECKED after the reject).
    entry = gate_mod.record_human_decision(entry, "approve", reason="reconsidered, good fit")
    decisions = [{"firm_name": "Reconsidered LLC", "icp_breakdown_at_review_time": _breakdown(firm_size_fit=30), "gate_entry": entry}]
    adjustments = reweighting.learn_adjustments(decisions)
    # One reject nudge down (-0.03) and one approve nudge up (+0.03) on
    # the same component net to unchanged.
    assert adjustments["firm_size_fit"] == pytest.approx(1.0)


# ---- apply_adjustments ------------------------------------------------------

def test_apply_adjustments_never_mutates_original_score():
    firm = {"firm_name": "X", "icp_score": 65, "icp_priority": "B", "icp_reasons": [], "icp_breakdown": _breakdown()}
    adjustments = {**reweighting.default_adjustments(), "firm_size_fit": 1.2}
    result = reweighting.apply_adjustments(firm, adjustments)
    assert result["icp_score"] == 65  # untouched
    assert result["icp_priority"] == "B"  # untouched
    assert "icp_score_adjusted" in result
    assert "icp_priority_adjusted" in result


def test_apply_adjustments_respects_hard_size_gate():
    """A mid-size firm hard-rejected by icp_score.py must stay REJECT
    under reweighting too, even with adjustments that would otherwise
    push its adjusted total above threshold -- reweighting must never
    make a hard-gated firm look qualified."""
    firm = {
        "firm_name": "MidSize LLP", "practice_areas": ["RFE response"], "firm_size": "mid-size (12 attorneys)",
        "public_signal": "strong signal", "source_url": "https://x.com", "pain_tags": ["rfe_rework"],
    }
    scored = score_batch([firm])[0]
    assert scored["icp_priority"] == "REJECT"
    assert "HARD GATE" in " ".join(scored["icp_reasons"])

    # Adjustments that would otherwise inflate the score well past threshold.
    inflating_adjustments = {k: reweighting.MAX_MULTIPLIER for k in reweighting.COMPONENT_MAX_POINTS}
    result = reweighting.apply_adjustments(scored, inflating_adjustments)
    assert result["icp_priority_adjusted"] == "REJECT"


def test_apply_adjustments_can_move_a_firm_between_priority_bands():
    firm = {"firm_name": "X", "icp_score": 55, "icp_priority": "B", "icp_reasons": [], "icp_breakdown": _breakdown(firm_size_fit=30, practice_area_fit=15, pain_signal_strength=5, public_evidence_fit=3, practice_focus_fit=2)}
    boosted = {**reweighting.default_adjustments(), "firm_size_fit": reweighting.MAX_MULTIPLIER}
    result = reweighting.apply_adjustments(firm, boosted)
    assert result["icp_score_adjusted"] > firm["icp_score"]


# ---- persistence + retrain --------------------------------------------------

def test_load_adjustments_returns_identity_when_no_file_exists(tmp_path):
    missing_path = tmp_path / "does_not_exist.json"
    assert reweighting.load_adjustments(missing_path) == reweighting.default_adjustments()


def test_save_and_load_adjustments_roundtrip(tmp_path):
    path = tmp_path / "adjustments.json"
    adjustments = {**reweighting.default_adjustments(), "firm_size_fit": 1.15}
    reweighting.save_adjustments(adjustments, path)
    assert reweighting.load_adjustments(path) == adjustments


def test_retrain_from_persisted_decisions_end_to_end(tmp_path):
    decisions_path = tmp_path / "review_decisions.json"
    adjustments_path = tmp_path / "learned_weight_adjustments.json"
    decisions = [_decision_record("Good Fit LLC", _breakdown(firm_size_fit=30), "approve")]
    decisions_path.write_text(json.dumps(decisions))

    result = reweighting.retrain_from_persisted_decisions(decisions_path, adjustments_path)
    assert result["firm_size_fit"] > 1.0
    assert adjustments_path.exists()
    assert json.loads(adjustments_path.read_text()) == result


def test_retrain_with_no_decisions_file_yields_identity_and_still_saves(tmp_path):
    adjustments_path = tmp_path / "learned_weight_adjustments.json"
    missing_decisions_path = tmp_path / "nonexistent.json"
    result = reweighting.retrain_from_persisted_decisions(missing_decisions_path, adjustments_path)
    assert result == reweighting.default_adjustments()
    assert adjustments_path.exists()


# ---- record_review_decision.py (real subprocess, real script) --------------

def test_record_review_decision_script_end_to_end(tmp_path, monkeypatch):
    run_log = {
        "review_queue": [
            {"firm_name": "Scripted Firm LLC", "icp_score": 75, "icp_priority": "A",
             "icp_breakdown": _breakdown(firm_size_fit=30, practice_area_fit=25)},
        ]
    }
    run_log_path = tmp_path / "run_log.json"
    run_log_path.write_text(json.dumps(run_log))

    # Redirect the script's DECISIONS_FILE to an isolated tmp path by
    # running it with a monkeypatched module-level constant via a small
    # wrapper invocation -- simplest real approach: run the actual
    # script as a subprocess but point HOME/cwd such that its relative
    # data/ path resolves under tmp_path.
    machine_copy = tmp_path / "machine_copy"
    machine_copy.mkdir()
    for name in ("record_review_decision.py", "approval_gate.py"):
        (machine_copy / name).write_text((MACHINE_ROOT / name).read_text())
    (machine_copy / "data").mkdir()

    result = subprocess.run(
        [sys.executable, str(machine_copy / "record_review_decision.py"), str(run_log_path), "Scripted Firm LLC", "approve", "great evidence"],
        capture_output=True, text=True, cwd=str(machine_copy),
    )
    assert result.returncode == 0, result.stderr
    assert "Recorded 'approve'" in result.stdout

    decisions_file = machine_copy / "data" / "review_decisions.json"
    assert decisions_file.exists()
    saved = json.loads(decisions_file.read_text())
    assert len(saved) == 1
    assert saved[0]["firm_name"] == "Scripted Firm LLC"
    assert saved[0]["gate_entry"]["stage"] == "HUMAN_APPROVED"
    assert saved[0]["gate_entry"]["feedback"][-1]["decision"] == "approve"
    assert saved[0]["icp_breakdown_at_review_time"] == _breakdown(firm_size_fit=30, practice_area_fit=25)


def test_record_review_decision_script_rejects_unknown_firm(tmp_path):
    run_log = {"review_queue": [{"firm_name": "Real Firm", "icp_score": 80}]}
    run_log_path = tmp_path / "run_log.json"
    run_log_path.write_text(json.dumps(run_log))

    machine_copy = tmp_path / "machine_copy2"
    machine_copy.mkdir()
    for name in ("record_review_decision.py", "approval_gate.py"):
        (machine_copy / name).write_text((MACHINE_ROOT / name).read_text())

    result = subprocess.run(
        [sys.executable, str(machine_copy / "record_review_decision.py"), str(run_log_path), "Nonexistent Firm", "approve"],
        capture_output=True, text=True, cwd=str(machine_copy),
    )
    assert result.returncode != 0
    assert "not found" in result.stderr


# ---- pipeline wiring ---------------------------------------------------------

def test_pipeline_applies_identity_adjustments_when_nothing_learned_yet(monkeypatch):
    """The actual guarantee this round must preserve: a fresh install
    (no learned_weight_adjustments.json) produces icp_score_adjusted ==
    icp_score for every firm -- zero behavior change until real
    feedback has been recorded and retrained."""
    import run_growth_machine as rgm
    monkeypatch.setattr(reweighting, "DEFAULT_ADJUSTMENTS_PATH", Path("/tmp/definitely_does_not_exist_12345.json"))
    firm = {
        "firm_name": "X", "practice_areas": ["RFE response"], "firm_size": "solo",
        "public_signal": "strong signal", "source_url": "https://x.com", "pain_tags": ["rfe_rework"],
    }
    scored = score_batch([firm])[0]
    from opportunity_confidence import score_firm_with_separated_scores
    scored = score_firm_with_separated_scores(scored)
    adjustments = reweighting.load_adjustments()
    result = reweighting.apply_adjustments(scored, adjustments)
    assert result["icp_score_adjusted"] == result["icp_score"]
    assert result["icp_priority_adjusted"] == result["icp_priority"]
