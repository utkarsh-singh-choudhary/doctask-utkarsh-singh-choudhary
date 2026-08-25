"""
dashboard.py — #15 (the persistence half): funnel.py's
conversion_dashboard() computes real numbers from one run's records,
but nothing kept them anywhere after that run's log file was written --
no way to see the trend across runs, only ever "the last run's
snapshot." This module closes that: every pipeline run appends its
dashboard to a durable history file, and render_dashboard_html.py (a
separate script) turns that history into an actual chart.
"""
from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path

DEFAULT_HISTORY_PATH = Path(__file__).resolve().parent / "data" / "dashboard_history.json"


def load_history(path: Path = DEFAULT_HISTORY_PATH) -> list[dict]:
    if not path.exists():
        return []
    return json.loads(path.read_text())


def record_snapshot(dashboard: dict, run_metadata: dict, path: Path = DEFAULT_HISTORY_PATH) -> dict:
    """Appends one run's conversion_dashboard() output, tagged with when
    it happened and enough run metadata (queries run, search client) to
    tell runs apart later. Returns the snapshot that was appended.
    Append-only -- a run's history entry is never edited or removed by
    this module, same "don't silently rewrite the record" discipline as
    approval_gate.py's stage history and negative_signals.py's
    audit-preserving override."""
    history = load_history(path)
    snapshot = {
        "recorded_at": datetime.now(timezone.utc).isoformat(),
        "run_metadata": run_metadata,
        "dashboard": dashboard,
    }
    history.append(snapshot)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(history, indent=2) + "\n")
    return snapshot


def trend_summary(history: list[dict]) -> dict:
    """A quick numeric summary across every recorded run -- how many
    runs, the min/max/latest qualified-rate, so a caller doesn't have
    to walk the raw history just to answer 'is this getting better.'
    Returns zeros/empty on an empty history rather than raising, since
    'no runs recorded yet' is a normal, expected state (every fresh
    install starts here)."""
    if not history:
        return {"run_count": 0, "latest": None, "qualified_rate_over_time": []}

    qualified_rates = []
    for snap in history:
        counts = snap["dashboard"]["reached_counts"]
        prospects = counts.get("prospect", 0) or 1
        qualified_rates.append({
            "recorded_at": snap["recorded_at"],
            "qualified_rate": round(counts.get("qualified", 0) / prospects, 3),
            "approved_rate": round(counts.get("approved", 0) / prospects, 3),
        })

    return {
        "run_count": len(history),
        "latest": history[-1],
        "qualified_rate_over_time": qualified_rates,
    }
