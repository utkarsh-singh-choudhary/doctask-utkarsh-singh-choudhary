#!/usr/bin/env python3
"""
retrain_weights.py — runs reweighting.retrain_from_persisted_decisions()
and prints a human-readable summary of what changed. Run this after
recording a batch of real decisions with record_review_decision.py.

Usage:
    python3 retrain_weights.py
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import reweighting


def main():
    before = reweighting.load_adjustments()
    after = reweighting.retrain_from_persisted_decisions()

    decisions_path = reweighting.DEFAULT_DECISIONS_PATH
    decision_count = 0
    if decisions_path.exists():
        import json
        decision_count = sum(
            len(d.get("gate_entry", {}).get("feedback", [])) for d in json.loads(decisions_path.read_text())
        )

    print(f"Retrained from {decision_count} recorded decision(s) in {decisions_path}")
    print()
    for component in sorted(after):
        before_val, after_val = before.get(component, 1.0), after[component]
        marker = "unchanged" if before_val == after_val else ("UP" if after_val > before_val else "DOWN")
        print(f"  {component:24s} {before_val:.4f} -> {after_val:.4f}  ({marker})")
    print()
    print(f"Saved to {reweighting.DEFAULT_ADJUSTMENTS_PATH}")
    print("Note: this only affects icp_score_adjusted/icp_priority_adjusted in future runs --")
    print("the pipeline's actual qualify/reject gate still uses the original icp_score.")


if __name__ == "__main__":
    main()
