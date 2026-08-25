"""
#15 (persistence half): tests for dashboard.py's history persistence
and render_dashboard_html.py's actual HTML output.
"""
import json
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))

import dashboard as dashboard_mod
import funnel as funnel_mod
import render_dashboard_html

MACHINE_ROOT = Path(__file__).resolve().parent.parent


def _sample_dashboard():
    firms = [{"firm_name": n} for n in ("A", "B", "C")]
    qualified = [{"firm_name": "A"}]
    records = funnel_mod.build_funnel_from_pipeline_run(firms, qualified, [])
    return funnel_mod.conversion_dashboard(records)


def test_load_history_empty_when_no_file(tmp_path):
    assert dashboard_mod.load_history(tmp_path / "nope.json") == []


def test_record_snapshot_persists_and_is_appendable(tmp_path):
    path = tmp_path / "history.json"
    dashboard_mod.record_snapshot(_sample_dashboard(), {"firms_scored": 3}, path)
    dashboard_mod.record_snapshot(_sample_dashboard(), {"firms_scored": 5}, path)

    history = dashboard_mod.load_history(path)
    assert len(history) == 2
    assert history[0]["run_metadata"]["firms_scored"] == 3
    assert history[1]["run_metadata"]["firms_scored"] == 5
    assert "recorded_at" in history[0]


def test_record_snapshot_never_overwrites_prior_entries(tmp_path):
    path = tmp_path / "history.json"
    for i in range(5):
        dashboard_mod.record_snapshot(_sample_dashboard(), {"run_number": i}, path)
    history = dashboard_mod.load_history(path)
    assert [h["run_metadata"]["run_number"] for h in history] == [0, 1, 2, 3, 4]


def test_trend_summary_on_empty_history():
    summary = dashboard_mod.trend_summary([])
    assert summary["run_count"] == 0
    assert summary["latest"] is None
    assert summary["qualified_rate_over_time"] == []


def test_trend_summary_computes_real_rates(tmp_path):
    path = tmp_path / "history.json"
    dashboard_mod.record_snapshot(_sample_dashboard(), {}, path)
    history = dashboard_mod.load_history(path)
    summary = dashboard_mod.trend_summary(history)
    assert summary["run_count"] == 1
    assert summary["qualified_rate_over_time"][0]["qualified_rate"] == round(1 / 3, 3)  # 1 of 3 qualified


# ---- HTML rendering ----------------------------------------------------

def test_render_with_no_history_shows_empty_state():
    html = render_dashboard_html.render([])
    assert "No runs recorded yet" in html
    assert "<html>" in html


def test_render_with_history_includes_real_numbers_and_svg_chart():
    snapshot = {
        "recorded_at": "2026-08-23T00:00:00+00:00",
        "run_metadata": {"firms_scored": 10},
        "dashboard": _sample_dashboard(),
    }
    html = render_dashboard_html.render([snapshot])
    assert "<svg" in html
    assert "prospect" in html  # a real funnel stage label, not a placeholder
    assert "2026-08-23T00:00:00" in html
    assert "external_only_stages" not in html  # raw dict keys shouldn't leak into the rendered page unformatted


def test_bar_chart_svg_scales_by_max_count():
    svg = render_dashboard_html._bar_chart_svg({"prospect": 10, "qualified": 5, "reviewed": 0, "approved": 0,
                                                  "contacted": 0, "replied": 0, "meeting": 0, "opportunity": 0})
    assert svg.count("<rect") == 8  # one bar per funnel stage


def test_bar_chart_svg_handles_all_zero_counts_without_dividing_by_zero():
    svg = render_dashboard_html._bar_chart_svg({stage: 0 for stage in funnel_mod.FUNNEL_STAGES})
    assert "<svg" in svg  # doesn't raise ZeroDivisionError


def test_render_dashboard_html_script_runs_end_to_end(tmp_path):
    """Runs the ACTUAL script as a subprocess against a real, isolated
    history file and confirms it writes real HTML to disk."""
    machine_copy = tmp_path / "machine_copy"
    machine_copy.mkdir()
    for name in ("render_dashboard_html.py", "dashboard.py", "funnel.py", "approval_gate.py"):
        (machine_copy / name).write_text((MACHINE_ROOT / name).read_text())
    (machine_copy / "data").mkdir()

    history_path = machine_copy / "data" / "dashboard_history.json"
    snapshot = {"recorded_at": "2026-08-23T00:00:00+00:00", "run_metadata": {"firms_scored": 7},
                "dashboard": _sample_dashboard()}
    history_path.write_text(json.dumps([snapshot]))

    output_path = machine_copy / "data" / "dashboard.html"
    result = subprocess.run(
        [sys.executable, str(machine_copy / "render_dashboard_html.py"), str(output_path)],
        capture_output=True, text=True, cwd=str(machine_copy),
    )
    assert result.returncode == 0, result.stderr
    assert output_path.exists()
    html = output_path.read_text()
    assert "<svg" in html
    assert "1 run(s) recorded" in html
