"""
compare_runs.py — side-by-side proof that the machine ran twice on fresh
batches, producing different (not recycled) output each time.

This exists because "record both runs" in the brief means the *evidence*
should be inspectable, not just two files sitting in a folder that nobody
diffs. Run this after both batches have been processed.

Usage:
    python3 compare_runs.py output/batch1_run_log.json output/batch2_run_log.json
"""

import json
import sys


def load(path: str) -> dict:
    try:
        with open(path) as f:
            return json.load(f)
    except FileNotFoundError:
        print(f"Error: run log not found: {path}", file=sys.stderr)
        sys.exit(1)
    except json.JSONDecodeError as e:
        print(f"Error: {path} is not valid JSON: {e}", file=sys.stderr)
        sys.exit(1)


def _is_growth_machine_log(record: dict) -> bool:
    """run_growth_machine.py logs use 'review_queue' + 'queries_run';
    outbound_machine.py logs use 'results' + 'input_file'. Support both
    so this script works for either evidence pair."""
    return "review_queue" in record


def _firm_names(record: dict) -> set[str]:
    if _is_growth_machine_log(record):
        return {r["firm_name"] for r in record["review_queue"]}
    return {r["firm_name"] for r in record["results"]}


def summarize(label: str, record: dict) -> None:
    if _is_growth_machine_log(record):
        print(f"\n=== {label} (queries: {record['queries_run']}) ===")
        print(f"  search client:        {record['search_client']}")
        print(f"  firms discovered:     {record['firms_discovered_this_run']}")
        print(f"  firms newly added:    {record['firms_newly_added']}")
        print(f"  firms qualified:      {record['firms_qualified']}")
        print(f"  firms rejected:       {record['firms_rejected']}")
        print(f"  drafts written:       {record['drafts_written']}")
        timings = record["stage_timings"]
        total = sum(timings.values())
        print(f"  total runtime:       {total*1000:.2f}ms")
        for stage, seconds in timings.items():
            pct = (seconds / total * 100) if total else 0
            print(f"    {stage:22s} {seconds*1000:7.3f}ms  ({pct:4.1f}%)")

        tag_counts: dict[str, int] = {}
        for r in record["review_queue"]:
            for tag in r.get("pain_tags", []) or []:
                tag_counts[tag] = tag_counts.get(tag, 0) + 1
        print(f"  pain tag distribution: {tag_counts}")
        return

    print(f"\n=== {label} ({record['input_file']}) ===")
    print(f"  firms processed:     {record['firms_processed']}")
    print(f"  drafts written:      {record['drafts_written']}")
    print(f"  records skipped:     {record['records_skipped']}")
    print(f"  records unclassified:{record['records_unclassified']}")
    timings = record["stage_timings"]
    total = sum(timings.values())
    print(f"  total runtime:       {total*1000:.2f}ms")
    for stage, seconds in timings.items():
        pct = (seconds / total * 100) if total else 0
        print(f"    {stage:22s} {seconds*1000:7.3f}ms  ({pct:4.1f}%)")

    tag_counts: dict[str, int] = {}
    for r in record["results"]:
        for tag in r.get("pain_tags", []):
            tag_counts[tag] = tag_counts.get(tag, 0) + 1
    print(f"  pain tag distribution: {tag_counts}")


def confirm_no_overlap(record1: dict, record2: dict) -> None:
    firms1 = _firm_names(record1)
    firms2 = _firm_names(record2)
    overlap = firms1 & firms2
    print(f"\n=== Fresh-batch check ===")
    if not firms1 or not firms2:
        print("  WARNING: one of the two runs produced zero firms in its results/review_queue "
              "-- this does not demonstrate a fresh batch, it demonstrates an empty rerun. "
              "Re-run with inputs/queries that actually discover something new.")
        return
    if overlap:
        print(f"  WARNING: {len(overlap)} firm(s) appear in both batches: {overlap}")
        print("  A 'fresh batch' should mean new inputs, not a repeat of the same firms.")
    else:
        print(f"  OK: zero overlap between the two batches ({len(firms1)} and {len(firms2)} "
              f"distinct firms) — this genuinely was two fresh runs, not one run shown twice.")


def main() -> None:
    if len(sys.argv) != 3:
        print("Usage: python3 compare_runs.py <run1.json> <run2.json>")
        sys.exit(1)

    record1 = load(sys.argv[1])
    record2 = load(sys.argv[2])

    summarize("Run 1", record1)
    summarize("Run 2", record2)
    confirm_no_overlap(record1, record2)


if __name__ == "__main__":
    main()
