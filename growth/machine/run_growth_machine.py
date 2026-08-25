#!/usr/bin/env python3
"""
run_growth_machine.py — the actual growth machine, not a personalization
demo with discovery bolted onto the side.

Prior shape of this repo:

    discover.py  ---writes--->  data/real_prospects_batch.json
                                          |
                                          v  (separate manual step)
                                 outbound_machine.py  --reads-->  a firm file

That means the "machine" only ever proved it could personalize whatever
prospects a human already handed it. This file closes that loop: one
command, one process, that finds NEW prospects, decides which of them are
actually worth a human's attention (ICP scoring), and only then drafts.

    DISCOVER  -->  ICP SCORE  -->  QUALIFY/REJECT  -->  ENRICH  -->
    PERSONALIZE  -->  QA  -->  REVIEW QUEUE  -->  LOG

Every stage's drop-off is counted and printed, same discipline as
outbound_machine.run(). Nothing in this file sends anything — it imports
only discover.py, icp_score.py, and outbound_machine.py, none of which
import a send-capable library (see verify_safety.py, extended below to
cover this file too).

RUN IT TWICE ON FRESH BATCHES (the brief's literal ask):
    python3 run_growth_machine.py --queries 3 --queries-start 0 \
        --prospects-file data/growth_machine_demo_prospects.json \
        --output output/growth_run_1.json
    python3 run_growth_machine.py --queries 2 --queries-start 3 \
        --prospects-file data/growth_machine_demo_prospects.json \
        --output output/growth_run_2.json

--queries-start lets the two invocations pull disjoint slices of
discover_mod.DEFAULT_QUERIES (5 queries total), so run 2 is not just a
re-run of run 1's queries against a now-already-seen prospect file --
it searches on genuinely different queries and (with a real API key)
would surface genuinely different real firms. With the offline
FakeSearchClient, each DEFAULT_QUERIES entry maps to its own distinct
fixture (see discovery/search_client.py), so disjoint query slices
produce disjoint fixture firms even fully offline -- see
compare_runs.py for the zero-overlap check this is meant to satisfy.
A separate --prospects-file is used for this demo pair specifically so
it never mixes fixture/test firms into data/real_prospects_batch.json,
which holds the real, hand-verified audience-task prospects.

Each run only drafts for firms *newly* discovered that run (see
--include-existing to also re-score/re-draft firms already on file).
Without an ANTHROPIC_API_KEY set, discovery runs against the offline
FakeSearchClient — see discover.py and discovery/search_client.py.
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

import discover as discover_mod
import outbound_machine as machine
from icp_score import PRIORITY_B_THRESHOLD, score_batch
import negative_signals as ns
import persona as persona_mod
import approval_gate as gate_mod
import funnel as funnel_mod
import dashboard as dashboard_mod
import evidence as evidence_mod
import reweighting
from opportunity_confidence import score_firm_with_separated_scores, score_personalization

HERE = Path(__file__).parent
DEFAULT_PROSPECTS_FILE = HERE / "data" / "real_prospects_batch.json"


def build_review_entry(scored_firm: dict, drafted_email: dict, personalization: dict, gate_entry: dict) -> dict:
    """One human-readable entry for the review queue: why the firm scored
    the way it did, what evidence backed it, and the draft itself — enough
    for a human to approve/reject in one glance without re-deriving
    anything the machine already computed.

    Extended this round with: opportunity/confidence split (#11),
    personalization specificity (#6), and the approval-gate stage this
    entry currently sits at (#7) -- a reviewer sees not just the draft
    but exactly how far through GENERATED -> EVIDENCE_CHECKED ->
    HUMAN_APPROVED -> READY it has progressed."""
    return {
        "firm_name": scored_firm["firm_name"],
        "icp_score": scored_firm["icp_score"],
        "icp_priority": scored_firm["icp_priority"],
        "icp_reasons": scored_firm["icp_reasons"],
        "icp_breakdown": scored_firm.get("icp_breakdown"),
        "opportunity_score": scored_firm.get("opportunity_score"),
        "confidence_score": scored_firm.get("confidence_score"),
        "icp_score_adjusted": scored_firm.get("icp_score_adjusted"),
        "icp_priority_adjusted": scored_firm.get("icp_priority_adjusted"),
        "public_signal": scored_firm.get("public_signal"),
        "source_url": scored_firm.get("source_url"),
        "pain_tags": scored_firm.get("pain_tags"),
        "persona": scored_firm.get("persona"),
        "contact_score": scored_firm.get("contact_score"),
        "draft_subject": drafted_email.get("subject"),
        "draft_body": drafted_email.get("body"),
        "personalization_score": personalization.get("personalization_score"),
        "personalization_basis": personalization.get("basis"),
        "approval_gate_stage": gate_entry["stage"],
        "human_review_required": True,
    }


def run_growth_machine(
    queries: int,
    output_path: Path,
    prospects_file: Path = DEFAULT_PROSPECTS_FILE,
    offline: bool = False,
    include_existing: bool = False,
    verbose: bool = True,
    queries_start: int = 0,
) -> dict:
    stage_timings: dict[str, float] = {}

    # ---- STAGE 1: DISCOVER ------------------------------------------------
    t0 = time.perf_counter()
    if offline:
        from discovery.search_client import FakeSearchClient
        client = FakeSearchClient()
    else:
        from discovery.search_client import RealAnthropicSearchClient
        client = RealAnthropicSearchClient.from_env()
    client_name = type(client).__name__

    start = max(0, queries_start)
    all_queries = discover_mod.DEFAULT_QUERIES[start : start + max(0, queries)]
    candidates, discovery_errors = discover_mod.discover(client, all_queries)

    existing = discover_mod.load_existing(prospects_file)
    merged, newly_discovered = discover_mod.merge_new(existing, candidates)
    stage_timings["discover_seconds"] = round(time.perf_counter() - t0, 6)

    firms_to_process = merged if include_existing else newly_discovered
    if verbose:
        print(f"[discover]    {len(all_queries)} quer{'y' if len(all_queries)==1 else 'ies'} run "
              f"via {client_name} -> {len(candidates)} parsed candidate(s), "
              f"{len(newly_discovered)} new (non-duplicate) firm(s)")
        for e in discovery_errors:
            print(f"  [skip] {e}", file=sys.stderr)

    if not firms_to_process:
        if verbose:
            print("No new firms discovered this run. Nothing further to do. "
                  "(Use --include-existing to re-run scoring/drafting on the "
                  "full existing prospect file instead.)")
        run_record = _empty_run_record(prospects_file, all_queries, client_name, stage_timings)
        _write_log(output_path, run_record)
        return run_record

    # ---- STAGE 2: ICP SCORE + QUALIFY/REJECT ------------------------------
    # Score needs enrich()'s pain_tags first, so enrich runs before scoring
    # even though "qualify before you spend effort personalizing" is the
    # conceptual order — enrichment here is cheap (regex, no network) so
    # doing it before the gate doesn't violate that principle in practice.
    t0 = time.perf_counter()
    enriched = [machine.enrich(f) for f in firms_to_process]
    scored = score_batch(enriched)
    # #11: attach opportunity_score (alias of icp_score) + independent
    # evidence-based confidence_score to every scored firm, qualified or
    # not -- confidence is a property of the evidence, not the fit call.
    scored = [score_firm_with_separated_scores(f) for f in scored]
    # #5/#12: attach a contact-level persona/buyer-role read on every firm.
    scored = [
        {**f, **{k: v for k, v in persona_mod.score_contact(f).items() if k != "firm_name"}}
        for f in scored
    ]
    # #2: negative-signal gate runs last, after scoring/persona, so it can
    # override a would-be-qualifying score/priority while preserving the
    # original numbers for audit (see negative_signals.apply_negative_signal_gate).
    # No firms in this pipeline's data sources currently carry negative
    # signals (that requires a human/CRM-sourced disqualifier, which this
    # offline run has no input for) -- the gate still runs every time so
    # it's exercised on every run, not just when data happens to trigger it.
    scored = ns.apply_negative_signal_gate(scored)
    # #14 (learned half): attach an ADVISORY icp_score_adjusted/
    # icp_priority_adjusted to every firm, learned from real recorded
    # human decisions (see reweighting.py). Loads as the identity (no
    # change) until retrain_weights.py has actually been run against at
    # least one recorded decision -- a fresh install behaves exactly as
    # before this existed. The pipeline's own qualify/reject gate below
    # still uses the original icp_score, not this adjusted one -- see
    # reweighting.py's module docstring for why.
    learned_adjustments = reweighting.load_adjustments()
    scored = [reweighting.apply_adjustments(f, learned_adjustments) for f in scored]
    stage_timings["enrich_and_score_seconds"] = round(time.perf_counter() - t0, 6)

    qualified = [f for f in scored if f["icp_priority"] in ("A", "B")]
    rejected = [f for f in scored if f["icp_priority"] == "REJECT"]
    if verbose:
        print(f"[qualify]     {len(qualified)}/{len(scored)} firms qualified "
              f"({sum(1 for f in qualified if f['icp_priority']=='A')} Priority A, "
              f"{sum(1 for f in qualified if f['icp_priority']=='B')} Priority B); "
              f"{len(rejected)} rejected below score {PRIORITY_B_THRESHOLD}")
        for f in rejected:
            print(f"  [reject] {f['firm_name']} (score {f['icp_score']}): {f['icp_reasons'][0]}")

    # ---- STAGE 3: PERSONALIZE (qualified firms only) ----------------------
    t0 = time.perf_counter()
    drafts = {f["firm_name"]: machine.write_email(f) for f in qualified}
    # #6: score how much of each draft is actually grounded in real
    # evidence-ledger claims versus generic practice-area boilerplate.
    personalization_scores = {
        f["firm_name"]: score_personalization(f, drafts[f["firm_name"]]) for f in qualified
    }
    stage_timings["personalize_seconds"] = round(time.perf_counter() - t0, 6)
    skipped = sum(1 for d in drafts.values() if d.get("skipped"))
    if verbose:
        print(f"[personalize] {len(drafts) - skipped}/{len(drafts)} drafts written "
              f"for qualified firms; {skipped} skipped (missing required fields)")

    # ---- STAGE 4: REVIEW QUEUE (#7: explicit approval-gate state machine) --
    # Every qualified, drafted firm gets a GENERATED approval-gate entry,
    # then is advanced to EVIDENCE_CHECKED using #10's real freshness
    # check against its evidence ledger -- never further than that
    # automatically. HUMAN_APPROVED and READY require an explicit human
    # decision via approval_gate.record_human_decision(), which this
    # offline pipeline run never calls itself (that's the entire point:
    # "never automatically send outreach").
    gate_entries = {}
    for f in qualified:
        if drafts[f["firm_name"]].get("skipped"):
            continue
        entry = gate_mod.new_entry(f["firm_name"])
        stale = evidence_mod.flag_stale_evidence(f)
        entry = gate_mod.mark_evidence_checked(entry, stale_claim_count=len(stale))
        gate_entries[f["firm_name"]] = entry

    review_queue = [
        build_review_entry(f, drafts[f["firm_name"]], personalization_scores[f["firm_name"]], gate_entries[f["firm_name"]])
        for f in qualified
        if not drafts[f["firm_name"]].get("skipped")
    ]

    # #8/#15: derive funnel records + conversion dashboard from this run's
    # real scored/qualified/gate state -- see funnel.py for why
    # contacted/replied/meeting/opportunity always read 0 from this
    # codebase alone.
    funnel_records = funnel_mod.build_funnel_from_pipeline_run(scored, qualified, list(gate_entries.values()))
    dashboard = funnel_mod.conversion_dashboard(funnel_records)
    # #15 (persistence half): every run's dashboard is appended to a
    # durable history file, not just written into this run's own log
    # and forgotten -- see dashboard.py. Real run metadata attached so a
    # later trend view can tell runs apart.
    dashboard_mod.record_snapshot(
        dashboard,
        run_metadata={
            "queries_run": all_queries, "search_client": client_name,
            "firms_scored": len(scored), "firms_qualified": len(qualified),
        },
    )

    # ---- STAGE 5: LOG -------------------------------------------------------
    t0 = time.perf_counter()
    if newly_discovered and not include_existing:
        prospects_file.write_text(json.dumps(merged, indent=2) + "\n")
    run_record = {
        "run_started_at": datetime.now(timezone.utc).isoformat(),
        "queries_run": all_queries,
        "search_client": client_name,
        "firms_discovered_this_run": len(candidates),
        "firms_newly_added": len(newly_discovered),
        "firms_scored": len(scored),
        "firms_qualified": len(qualified),
        "firms_rejected": len(rejected),
        "drafts_written": len(drafts) - skipped,
        "stage_timings": stage_timings,
        "safety_note": (
            "NO OUTBOUND SEND OCCURRED. Discovery only reads public web content "
            "via Claude's web_search tool (or the offline FakeSearchClient). "
            "No email, DM, or message was transmitted to any real person or company."
        ),
        "rejected_firms": [
            {"firm_name": f["firm_name"], "icp_score": f["icp_score"], "icp_reasons": f["icp_reasons"]}
            for f in rejected
        ],
        "review_queue": review_queue,
        "funnel_dashboard": dashboard,
    }
    stage_timings["log_seconds"] = round(time.perf_counter() - t0, 6)
    _write_log(output_path, run_record)

    if verbose:
        print(f"[log]         written to {output_path}")
        print(f"Run complete: {len(qualified)} qualified, {len(rejected)} rejected, "
              f"{len(drafts) - skipped} drafts in the review queue.")
        print("No messages were sent. This run only produced drafts, scores, and a log file.")

    return run_record


def _empty_run_record(prospects_file, queries, client_name, stage_timings) -> dict:
    return {
        "run_started_at": datetime.now(timezone.utc).isoformat(),
        "queries_run": queries,
        "search_client": client_name,
        "firms_discovered_this_run": 0,
        "firms_newly_added": 0,
        "firms_scored": 0,
        "firms_qualified": 0,
        "firms_rejected": 0,
        "drafts_written": 0,
        "stage_timings": stage_timings,
        "safety_note": "NO OUTBOUND SEND OCCURRED. No new firms this run.",
        "rejected_firms": [],
        "review_queue": [],
    }


def _write_log(output_path: Path, run_record: dict) -> None:
    output_path.parent.mkdir(parents=True, exist_ok=True)
    with open(output_path, "w") as f:
        json.dump(run_record, f, indent=2)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--queries", type=int, default=len(discover_mod.DEFAULT_QUERIES))
    parser.add_argument("--queries-start", type=int, default=0,
                         help="offset into discover_mod.DEFAULT_QUERIES, so a second run can use "
                              "a disjoint slice of queries instead of repeating the first run's")
    parser.add_argument("--output", type=Path, default=HERE / "output" / "growth_run.json")
    parser.add_argument("--prospects-file", type=Path, default=DEFAULT_PROSPECTS_FILE)
    parser.add_argument("--offline", action="store_true", help="force the offline FakeSearchClient")
    parser.add_argument("--include-existing", action="store_true",
                         help="also score/draft for firms already on file, not just newly discovered ones")
    parser.add_argument("--quiet", action="store_true")
    args = parser.parse_args()

    run_growth_machine(
        queries=args.queries,
        output_path=args.output,
        prospects_file=args.prospects_file,
        offline=args.offline,
        include_existing=args.include_existing,
        verbose=not args.quiet,
        queries_start=args.queries_start,
    )


if __name__ == "__main__":
    main()
