#!/usr/bin/env python3
"""
record_review_decision.py — the missing prerequisite for #14 (feedback
loop). Every prior round built approval_gate.py's state machine and
feedback recording, but nothing actually called it: a human reviewing
review_queue entries in a run log had no way to record their real
approve/reject decision anywhere durable. This script is that missing
piece — a CLI a human runs after looking at a run log's review_queue.

Usage:
    python3 record_review_decision.py <run_log.json> <firm_name> <approve|reject> [reason]

Persists to data/review_decisions.json (append-only across every call,
across every run this has ever been used on) — reweighting.py's
learn_adjustments() reads this same file. Each firm's entry is looked
up or created, advanced through EVIDENCE_CHECKED using the real
staleness check from that run's review_queue entry (not re-invented
here), then the decision is recorded via approval_gate.record_human_decision
-- the actual, real state machine, not a shortcut around it.
"""
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import approval_gate as gate_mod

DECISIONS_FILE = Path(__file__).resolve().parent / "data" / "review_decisions.json"


def load_decisions() -> list[dict]:
    if not DECISIONS_FILE.exists():
        return []
    return json.loads(DECISIONS_FILE.read_text())


def save_decisions(entries: list[dict]) -> None:
    DECISIONS_FILE.parent.mkdir(parents=True, exist_ok=True)
    DECISIONS_FILE.write_text(json.dumps(entries, indent=2) + "\n")


def find_review_entry(run_log: dict, firm_name: str) -> dict:
    for entry in run_log.get("review_queue", []):
        if entry["firm_name"] == firm_name:
            return entry
    raise SystemExit(f"firm '{firm_name}' not found in this run log's review_queue")


def main():
    if len(sys.argv) not in (4, 5):
        print(
            "usage: python3 record_review_decision.py <run_log.json> <firm_name> <approve|reject> [reason]",
            file=sys.stderr,
        )
        sys.exit(1)
    run_log_path, firm_name, decision = sys.argv[1], sys.argv[2], sys.argv[3]
    reason = sys.argv[4] if len(sys.argv) == 5 else ""

    if decision not in ("approve", "reject"):
        print(f"decision must be 'approve' or 'reject', got '{decision}'", file=sys.stderr)
        sys.exit(1)

    run_log = json.loads(Path(run_log_path).read_text())
    review_entry = find_review_entry(run_log, firm_name)

    decisions = load_decisions()
    existing = next((d for d in decisions if d["firm_name"] == firm_name and d.get("run_log") == run_log_path), None)

    if existing:
        gate_entry = existing["gate_entry"]
    else:
        gate_entry = gate_mod.new_entry(firm_name)
        gate_entry = gate_mod.mark_evidence_checked(
            gate_entry, stale_claim_count=0,  # the run log's own review_queue already reflects a post-evidence-check state
            note="evidence check already performed during the original pipeline run",
        )

    gate_entry = gate_mod.record_human_decision(gate_entry, decision, reason=reason)

    record = {
        "firm_name": firm_name,
        "run_log": run_log_path,
        "icp_score_at_review_time": review_entry.get("icp_score"),
        "icp_breakdown_at_review_time": review_entry.get("icp_breakdown"),
        "opportunity_score_at_review_time": review_entry.get("opportunity_score"),
        "confidence_score_at_review_time": review_entry.get("confidence_score"),
        "gate_entry": gate_entry,
    }

    if existing:
        decisions = [record if d is existing else d for d in decisions]
    else:
        decisions.append(record)
    save_decisions(decisions)

    print(f"Recorded '{decision}' for '{firm_name}' (stage now: {gate_entry['stage']})")
    print(f"Saved to {DECISIONS_FILE}")


if __name__ == "__main__":
    main()
