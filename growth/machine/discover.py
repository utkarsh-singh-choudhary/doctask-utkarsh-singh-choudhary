#!/usr/bin/env python3
"""
discover.py — live "find" stage, replacing the static real_prospects_batch.json
with a machine that actually searches at runtime.

WHAT THIS DOES
Runs a set of queries against SearchClient (real web search via Claude's
API, or the offline Fake), parses each response into a firm-record
candidate, validates it against the same schema outbound_machine.py
already consumes, deduplicates against firms already on file, and
appends the genuinely-new ones to data/real_prospects_batch.json.

WHAT THIS DOES NOT DO
It never contacts a firm. Every record this script writes has
contacted: false, enforced in code (_to_record always sets it, callers
cannot override it) and re-checked by verify_safety.py. It also never
imports a send-capable library (see FORBIDDEN_IMPORTS check in
verify_safety.py, extended to cover this file).

USAGE
    export ANTHROPIC_API_KEY=sk-...        # optional -- omit to use the offline Fake client
    python3 discover.py --queries 3
    python3 discover.py --queries 3 --dry-run   # print candidates, don't write to disk

Every run appends to data/real_prospects_batch.json (or writes a fresh
file if it doesn't exist yet) and is safe to re-run: duplicates are
skipped by firm_name, never double-added.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from discovery.search_client import RealAnthropicSearchClient, SearchClientError

HERE = Path(__file__).parent
DEFAULT_OUTPUT = HERE / "data" / "real_prospects_batch.json"

DEFAULT_QUERIES = [
    "solo immigration attorney blog post about RFE or NOID response burden",
    "boutique immigration law firm LinkedIn post about manual support letter drafting",
    "small immigration law firm website mentioning custom-written case briefs or templates",
    "immigration paralegal complaining about late-night document prep on social media",
    "solo practice immigration lawyer AILA directory high case volume small firm",
]


class DiscoveryError(Exception):
    pass


def _parse_candidate(raw_text: str, source_url_fallback: str | None) -> dict | None:
    """Parses one model response into a firm-record dict, or None if the
    model reported no match / the JSON was malformed. Never raises on bad
    input -- a malformed candidate is a skip, not a crash, matching
    outbound_machine.py's existing "skip, don't crash" posture."""
    text = raw_text.strip()
    # tolerate the model wrapping JSON in markdown fences despite instructions
    if text.startswith("```"):
        text = text.strip("`")
        if text.lower().startswith("json"):
            text = text[4:]
        text = text.strip()

    try:
        payload = json.loads(text)
    except json.JSONDecodeError:
        return None

    if not isinstance(payload, dict) or not payload.get("firm_name"):
        return None

    required = ["firm_name", "location", "practice_areas", "firm_size_estimate", "public_signal_raw"]
    if not all(k in payload for k in required):
        return None

    source_url = payload.get("source_url") or source_url_fallback
    if not source_url:
        return None  # no citation, no record -- every real-prospect claim must be traceable

    return {
        "firm_name": payload["firm_name"],
        "location": payload["location"],
        "practice_areas": payload["practice_areas"],
        "firm_size": payload["firm_size_estimate"],
        "public_signal": payload["public_signal_raw"],
        "contact_role": "Unknown (discovered record — role not yet researched)",
        "source_url": source_url,
        "contacted": False,  # never settable by the parsed payload itself
        "discovered_via": "discover.py live search",
    }


def discover(client, queries: list[str]) -> tuple[list[dict], list[str]]:
    """Runs every query, returns (candidates, errors). A query that fails
    or a response that doesn't parse is logged as a skip, never a crash --
    a partial discovery run still returns whatever it found."""
    candidates: list[dict] = []
    errors: list[str] = []
    for q in queries:
        try:
            results = client.search(q)
        except SearchClientError as e:
            errors.append(str(e))
            continue
        for r in results:
            record = _parse_candidate(r.text, r.citations[0] if r.citations else None)
            if record is not None:
                candidates.append(record)
    return candidates, errors


def load_existing(path: Path) -> list[dict]:
    if not path.exists():
        return []
    return json.loads(path.read_text())


def merge_new(existing: list[dict], candidates: list[dict]) -> tuple[list[dict], list[dict]]:
    """Returns (merged_list, newly_added). Dedupes by firm_name
    (case-insensitive) so re-running discover.py is always safe."""
    known = {f["firm_name"].strip().lower() for f in existing}
    new = []
    for c in candidates:
        key = c["firm_name"].strip().lower()
        if key in known:
            continue
        known.add(key)
        new.append(c)
    return existing + new, new


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--queries", type=int, default=len(DEFAULT_QUERIES),
                         help=f"how many of the {len(DEFAULT_QUERIES)} built-in queries to run")
    parser.add_argument("--output", type=Path, default=DEFAULT_OUTPUT)
    parser.add_argument("--dry-run", action="store_true", help="print candidates, don't write to disk")
    parser.add_argument("--offline", action="store_true", help="force the offline Fake client even if ANTHROPIC_API_KEY is set")
    args = parser.parse_args()

    if args.offline:
        from discovery.search_client import FakeSearchClient
        client = FakeSearchClient()
        print("Using offline FakeSearchClient (--offline passed).")
    else:
        client = RealAnthropicSearchClient.from_env()
        print(f"Using {type(client).__name__}"
              + ("" if type(client).__name__ == "RealAnthropicSearchClient" else " (no ANTHROPIC_API_KEY found)."))

    queries = DEFAULT_QUERIES[: max(0, args.queries)]
    candidates, errors = discover(client, queries)

    for e in errors:
        print(f"  [skip] {e}", file=sys.stderr)

    print(f"Parsed {len(candidates)} usable candidate(s) from {len(queries)} quer{'y' if len(queries)==1 else 'ies'}.")

    existing = load_existing(args.output)
    merged, new = merge_new(existing, candidates)

    for f in new:
        print(f"  + {f['firm_name']} ({f['location']}) — {f['source_url']}")
    if not new:
        print("  (no new, non-duplicate firms this run)")

    if args.dry_run:
        print("\n--dry-run: not writing to disk.")
        return 0

    if new:
        args.output.write_text(json.dumps(merged, indent=2) + "\n")
        print(f"\nWrote {len(merged)} total record(s) to {args.output}")
    else:
        print("\nNothing new to write.")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
