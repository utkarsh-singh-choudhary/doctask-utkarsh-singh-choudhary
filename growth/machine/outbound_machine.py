"""
SuperDocs Growth Machine — Outbound + Enrichment (Task 1)
==========================================================

WHAT THIS IS
Finds a specific audience (solo/boutique immigration law firms), enriches each
firm with a public signal that points at a real editing/rework pain point, and
writes a personalized outreach email that a human at the firm would plausibly
stop and read.

HARD SAFETY RULE (per the task brief)
This script NEVER sends anything, anywhere, to anyone. There is no email-sending
code in this file, no SMTP client, no API call to any messaging provider. The
only side effect is writing a JSON log to disk. This is deliberate and is the
bright line the brief requires: "nothing your machine produces is sent to any
real person or any real company."

INPUT DATA
All firms in data/batch1_firms.json and data/batch2_firms.json are real-style
but fabricated for this task (synthetic). Firm names are invented; they are not
real companies. This keeps the machine's outputs safely inside the "public or
synthetic targets only" rule while still testing realistic personalization.

DETERMINISM
The machine produces byte-identical email content (aside from timestamps) on
repeat runs against the same input. This is deliberate and tested — see
tests/test_outbound_machine.py::test_determinism. "A machine that behaves the
second time exactly as it did the first" is a criterion named explicitly in
the task brief, so it is verified, not just asserted.

RUN IT TWICE (fresh batches — new firms, not a patched re-run)
    python outbound_machine.py data/batch1_firms.json output/batch1_run_log.json
    python outbound_machine.py data/batch2_firms.json output/batch2_run_log.json

Run --help for CLI options.
"""

import argparse
import csv
import hashlib
import json
import re
import sys
import time
from datetime import datetime, timezone
from pathlib import Path


# ---------------------------------------------------------------------------
# STAGE 1: FIND — load the audience (in a real deployment this stage would
# pull from AILA's public member directory or a LinkedIn search; here it
# reads the pre-built synthetic firm list, which stands in for that source).
# ---------------------------------------------------------------------------
def load_firms(path: str) -> list[dict]:
    """Loads firm records from either JSON or CSV. CSV support exists
    because a real 'find' stage source (an AILA directory export, a
    LinkedIn Sales Navigator export) comes out as CSV, not hand-authored
    JSON — the machine needs to accept the format its real source would
    actually produce, not just the format that was convenient to write
    fixtures in.

    CSV columns expected: firm_name, practice_areas, firm_size,
    public_signal, contact_role. practice_areas may be a single value or
    multiple values separated by ';' (e.g. "H-1B;PERM").
    """
    p = Path(path)
    if not p.exists():
        raise FileNotFoundError(f"Input file not found: {path}")

    if p.suffix.lower() == ".csv":
        return _load_firms_csv(p)
    return _load_firms_json(p)


def _load_firms_json(p: Path) -> list[dict]:
    with open(p, "r") as f:
        try:
            firms = json.load(f)
        except json.JSONDecodeError as e:
            raise ValueError(f"{p} is not valid JSON: {e}") from e

    if not isinstance(firms, list):
        raise ValueError(f"{p} must contain a JSON list of firm records")
    if not firms:
        raise ValueError(f"No firms found in {p}")
    return firms


def _load_firms_csv(p: Path) -> list[dict]:
    with open(p, "r", newline="") as f:
        reader = csv.DictReader(f)
        firms = []
        for row in reader:
            firm = dict(row)
            raw_practice_areas = firm.get("practice_areas", "")
            firm["practice_areas"] = (
                [pa.strip() for pa in raw_practice_areas.split(";") if pa.strip()]
                if raw_practice_areas
                else []
            )
            firms.append(firm)

    if not firms:
        raise ValueError(f"No firms found in {p}")
    return firms


# ---------------------------------------------------------------------------
# STAGE 2: ENRICH — turn the raw public signal into a structured "pain point"
# and a concrete hook line the email can reference. This is a rules-based
# extractor rather than a black box: it looks for known pain categories in
# the public_signal text and tags the firm accordingly.
# ---------------------------------------------------------------------------
PAIN_PATTERNS = {
    "rfe_rework": re.compile(r"RFE|Request for Evidence|revision|rework", re.I),
    "manual_drafting": re.compile(r"custom-writ|copy-past|drafts? every|from scratch|personally drafts", re.I),
    "template_maintenance": re.compile(r"template", re.I),
    "volume_vs_headcount": re.compile(r"3x their size|100\+ active files|caseload typical", re.I),
    "qa_bottleneck": re.compile(r"document QA|QA work", re.I),
}


def enrich(firm: dict) -> dict:
    signal = firm.get("public_signal", "")
    tags = [tag for tag, pattern in PAIN_PATTERNS.items() if pattern.search(signal)]
    if not tags:
        tags = ["unclassified"]  # never invent a pain point we can't support

    enriched = dict(firm)
    enriched["pain_tags"] = tags
    enriched["enriched_at"] = datetime.now(timezone.utc).isoformat()
    return enriched


# ---------------------------------------------------------------------------
# STAGE 3: PERSONALIZE — write an email that reads like a human read the
# specific public signal, not a mail-merge.
#
# Each pain tag has THREE hook variants, not one. A deterministic hash of the
# firm's own name picks which variant that firm gets — same firm always gets
# the same variant (determinism holds), but two firms sharing a pain tag do
# not receive identical copy (personalization holds at volume, addressing the
# exact failure mode named in measurement/numbers.md: "at 10x volume many
# firms will share near-identical email bodies").
# ---------------------------------------------------------------------------
PAIN_COPY_VARIANTS = {
    "rfe_rework": [
        "the turnaround hit whenever an RFE comes back and half your supporting "
        "documents need re-drafting under deadline pressure",
        "how much of an RFE response ends up being document rework rather than "
        "new legal analysis",
        "the scramble an RFE creates when supporting documents have to be revised "
        "fast, all at once",
    ],
    "manual_drafting": [
        "how much of every petition letter still gets built by hand, case by case, "
        "even when 80% of the structure is the same as the last one",
        "how much time goes into rebuilding a petition letter from scratch when "
        "most of it repeats from the last case",
        "the hours spent hand-adjusting a document that's structurally almost "
        "identical to the one before it",
    ],
    "template_maintenance": [
        "how much upkeep your template library takes every time a form or a "
        "client's facts change",
        "how much manual maintenance your templates need every time something "
        "in a case shifts",
        "the overhead of keeping a template library current as forms and facts "
        "keep changing",
    ],
    "volume_vs_headcount": [
        "how thin document prep gets stretched across a caseload sized for a "
        "much bigger team",
        "how much pressure a caseload like yours puts on document turnaround "
        "given the team handling it",
        "the gap between your caseload size and the document-prep capacity "
        "behind it",
    ],
    "qa_bottleneck": [
        "how much time your team spends double-checking documents by hand "
        "before they go out",
        "the hours that go into manual QA on documents before they're filed",
        "how much review time is spent catching errors by hand before a "
        "document goes out the door",
    ],
    "unclassified": [
        "how much manual editing goes into getting a filing-ready document out "
        "the door",
        "how much hands-on document work sits between a case's facts and a "
        "filing-ready result",
        "how much of the day-to-day work comes down to manually shaping "
        "documents into something ready to file",
    ],
}


def pick_variant(firm_name: str, variants: list[str]) -> str:
    """Deterministic selection: same firm always gets the same variant, but
    variant choice isn't a fixed lookup by pain tag alone, which is what
    creates near-duplicate copy across firms sharing a tag."""
    digest = hashlib.sha256(firm_name.encode("utf-8")).hexdigest()
    index = int(digest, 16) % len(variants)
    return variants[index]


def smart_lower(phrase: str) -> str:
    """Lowercase a practice-area phrase for mid-sentence use, but preserve
    acronyms (RFE, NOID, H-1B, O-1A) instead of mangling them.

    A blanket .lower() turns "RFE and NOID Response" into "rfe and noid
    response" -- exactly the kind of broken-looking output that tells a
    sharp reader this was templated, not personalized. A word is treated as
    an acronym/code (and left untouched) if it contains two or more
    uppercase letters; otherwise it's lowercased normally.
    """
    words = phrase.split()
    result = []
    for word in words:
        uppercase_count = sum(1 for c in word if c.isupper())
        result.append(word if uppercase_count >= 2 else word.lower())
    return " ".join(result)


REQUIRED_FIELDS = ["firm_name", "practice_areas", "contact_role"]


def write_email(firm: dict) -> dict:
    missing = [field for field in REQUIRED_FIELDS if not firm.get(field)]
    if missing:
        # Don't crash the whole batch over one bad record, and don't
        # silently invent a name/role/practice area either — flag it and
        # move on, per "never bluffs" (it applies to the machine's own
        # honesty about its inputs, not just to claims about the product).
        return {
            "firm_name": firm.get("firm_name", "UNKNOWN"),
            "skipped": True,
            "reason": f"missing required field(s): {', '.join(missing)}",
            "generated_at": datetime.now(timezone.utc).isoformat(),
        }

    primary_tag = firm["pain_tags"][0]
    hook = pick_variant(firm["firm_name"], PAIN_COPY_VARIANTS[primary_tag])
    practice_area = smart_lower(firm["practice_areas"][0])

    subject = f"A faster way to handle {practice_area} paperwork at {firm['firm_name']}"

    body = (
        f"Hi — reaching out to {firm['contact_role']} at {firm['firm_name']}.\n\n"
        f"Came across your firm's work in {practice_area}, and noticed "
        f"{hook}. That's usually a sign the bottleneck isn't the legal judgment — "
        f"it's the manual editing loop around it.\n\n"
        f"SuperDocs makes targeted, reviewed edits directly inside a document "
        f"instead of you rebuilding it by hand: you point at what needs to change, "
        f"it proposes the edit in place, you approve or reject each one, and the "
        f"rest of the document stays untouched.\n\n"
        f"Happy to show a 10-minute version of this against a real petition letter "
        f"template if useful — no pressure either way.\n\n"
        f"— [Your name], SuperDocs"
    )

    return {
        "firm_name": firm["firm_name"],
        "to_role": firm["contact_role"],
        "subject": subject,
        "body": body,
        "primary_pain_tag": primary_tag,
        "skipped": False,
        "generated_at": datetime.now(timezone.utc).isoformat(),
    }


# ---------------------------------------------------------------------------
# STAGE 4: LOG — the only side effect this machine has. No network calls,
# no email client, no messaging API. Writing to disk is deliberate: it is
# the audit trail that proves the machine ran without ever contacting anyone.
#
# Every stage is timed and every drop-off is counted. This is what the brief
# means by "numbers that show you know what each stage costs and loses" —
# applied to the machine's own execution, not just to hypothetical funnel
# metrics on a page nobody can check.
# ---------------------------------------------------------------------------
def run(input_path: str, output_path: str, verbose: bool = True) -> dict:
    stage_timings = {}

    t0 = time.perf_counter()
    firms = load_firms(input_path)
    stage_timings["find_seconds"] = round(time.perf_counter() - t0, 6)
    if verbose:
        print(f"[find]        {len(firms)} firms loaded from {input_path}")

    t0 = time.perf_counter()
    enriched_firms = [enrich(f) for f in firms]
    stage_timings["enrich_seconds"] = round(time.perf_counter() - t0, 6)
    unclassified = sum(1 for e in enriched_firms if e["pain_tags"] == ["unclassified"])
    if verbose:
        print(
            f"[enrich]      {len(firms) - unclassified}/{len(firms)} matched a specific "
            f"pain tag; {unclassified} fell back to unclassified"
        )

    t0 = time.perf_counter()
    drafted_emails = [write_email(f) for f in enriched_firms]
    stage_timings["personalize_seconds"] = round(time.perf_counter() - t0, 6)
    skipped_count = sum(1 for e in drafted_emails if e.get("skipped"))
    if verbose:
        print(
            f"[personalize] {len(firms) - skipped_count}/{len(firms)} drafts written; "
            f"{skipped_count} skipped (missing required fields)"
        )

    run_record = {
        "run_started_at": datetime.now(timezone.utc).isoformat(),
        "input_file": input_path,
        "firms_processed": len(firms),
        "drafts_written": len(firms) - skipped_count,
        "records_skipped": skipped_count,
        "records_unclassified": unclassified,
        "stage_timings": stage_timings,
        "safety_note": (
            "NO OUTBOUND SEND OCCURRED. This log is the complete output of the run. "
            "No email, DM, or message was transmitted to any real person or company."
        ),
        "results": [
            {**enriched_firms[i], "drafted_email": drafted_emails[i]}
            for i in range(len(firms))
        ],
    }

    t0 = time.perf_counter()
    Path(output_path).parent.mkdir(parents=True, exist_ok=True)
    with open(output_path, "w") as f:
        json.dump(run_record, f, indent=2)
    stage_timings["log_seconds"] = round(time.perf_counter() - t0, 6)

    if verbose:
        print(f"[log]         written to {output_path}")
        print(
            f"Run complete: {run_record['drafts_written']} drafted, "
            f"{skipped_count} skipped, {unclassified} unclassified, out of "
            f"{len(firms)} firms."
        )
        print("No messages were sent. This run only produced drafts and a log file.")

    return run_record


def main() -> None:
    parser = argparse.ArgumentParser(
        description=(
            "SuperDocs growth machine: finds, enriches, and drafts personalized "
            "outreach for a target audience. Never sends anything — drafts and "
            "logs only."
        )
    )
    parser.add_argument("input_path", help="Path to input firms JSON file")
    parser.add_argument("output_path", help="Path to write the run log JSON")
    parser.add_argument(
        "--quiet", action="store_true", help="Suppress stage-by-stage console output"
    )
    args = parser.parse_args()

    try:
        run(args.input_path, args.output_path, verbose=not args.quiet)
    except (FileNotFoundError, ValueError) as e:
        print(f"Error: {e}", file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    main()
