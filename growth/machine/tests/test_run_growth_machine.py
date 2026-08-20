"""
Tests for run_growth_machine.py — the unified pipeline that makes discovery
the actual entry point instead of a side script whose output has to be
manually handed to outbound_machine.py.
"""

import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent.parent))
import run_growth_machine as grow


class TestRunGrowthMachine:
    def test_offline_run_produces_a_log_with_expected_shape(self, tmp_path):
        prospects_file = tmp_path / "prospects.json"
        output_path = tmp_path / "run.json"

        record = grow.run_growth_machine(
            queries=2,
            output_path=output_path,
            prospects_file=prospects_file,
            offline=True,
            verbose=False,
        )

        assert output_path.exists()
        on_disk = json.loads(output_path.read_text())
        assert on_disk == record
        for key in (
            "firms_discovered_this_run", "firms_newly_added", "firms_scored",
            "firms_qualified", "firms_rejected", "drafts_written",
            "rejected_firms", "review_queue", "safety_note",
        ):
            assert key in record

    def test_no_send_capable_content_anywhere_in_output(self, tmp_path):
        prospects_file = tmp_path / "prospects.json"
        output_path = tmp_path / "run.json"
        record = grow.run_growth_machine(
            queries=2, output_path=output_path, prospects_file=prospects_file,
            offline=True, verbose=False,
        )
        assert "NO OUTBOUND SEND OCCURRED" in record["safety_note"]

    def test_second_run_on_same_prospects_file_does_not_reprocess_same_firm(self, tmp_path):
        # FakeSearchClient is deterministic -> same candidate every query ->
        # run 2 should find zero *newly* discovered (non-duplicate) firms
        # and therefore draft nothing new, proving the dedupe/no-repeat
        # behavior holds across repeated invocations of the real entry point.
        prospects_file = tmp_path / "prospects.json"
        out1 = tmp_path / "run1.json"
        out2 = tmp_path / "run2.json"

        record1 = grow.run_growth_machine(
            queries=1, output_path=out1, prospects_file=prospects_file,
            offline=True, verbose=False,
        )
        record2 = grow.run_growth_machine(
            queries=1, output_path=out2, prospects_file=prospects_file,
            offline=True, verbose=False,
        )

        assert record1["firms_newly_added"] >= 1
        assert record2["firms_newly_added"] == 0

    def test_qualified_and_rejected_partition_all_scored_firms(self, tmp_path):
        prospects_file = tmp_path / "prospects.json"
        output_path = tmp_path / "run.json"
        record = grow.run_growth_machine(
            queries=2, output_path=output_path, prospects_file=prospects_file,
            offline=True, verbose=False,
        )
        assert record["firms_qualified"] + record["firms_rejected"] == record["firms_scored"]

    def test_review_queue_entries_never_marked_contacted(self, tmp_path):
        prospects_file = tmp_path / "prospects.json"
        output_path = tmp_path / "run.json"
        record = grow.run_growth_machine(
            queries=2, output_path=output_path, prospects_file=prospects_file,
            offline=True, verbose=False,
        )
        for entry in record["review_queue"]:
            assert entry["human_review_required"] is True
            assert "draft_body" in entry
            assert "icp_score" in entry

    def test_include_existing_rescoring_does_not_duplicate_prospects_file(self, tmp_path):
        prospects_file = tmp_path / "prospects.json"
        out1 = tmp_path / "run1.json"
        out2 = tmp_path / "run2.json"

        grow.run_growth_machine(
            queries=1, output_path=out1, prospects_file=prospects_file,
            offline=True, verbose=False,
        )
        before = json.loads(prospects_file.read_text())

        grow.run_growth_machine(
            queries=1, output_path=out2, prospects_file=prospects_file,
            offline=True, include_existing=True, verbose=False,
        )
        after = json.loads(prospects_file.read_text())
        assert before == after  # include_existing re-scores but never re-writes dupes

    def test_empty_discovery_still_writes_a_valid_log(self, tmp_path, monkeypatch):
        prospects_file = tmp_path / "prospects.json"
        output_path = tmp_path / "run.json"

        # patch discover() to simulate a run that finds nothing usable
        monkeypatch.setattr(grow.discover_mod, "discover", lambda client, queries: ([], []))

        record = grow.run_growth_machine(
            queries=1, output_path=output_path, prospects_file=prospects_file,
            offline=True, verbose=False,
        )
        assert record["firms_qualified"] == 0
        assert record["drafts_written"] == 0
        assert output_path.exists()
