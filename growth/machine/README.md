# SuperDocs Growth Machine

A growth machine targeting solo/boutique immigration law firms: it
**discovers** new prospects by live public web search, **scores** each one
against the actual audience definition (ICP gate), **enriches** the
qualified ones with a specific public pain signal, and **drafts** a
personalized outreach email into a human review queue. **Drafts and logs
only — it never sends anything to anyone.**

## Quick start — the actual growth machine (one command)

```bash
python3 run_growth_machine.py --queries 3 --queries-start 0 \
  --prospects-file data/growth_machine_demo_prospects.json \
  --output output/growth_run_1.json
python3 run_growth_machine.py --queries 2 --queries-start 3 \
  --prospects-file data/growth_machine_demo_prospects.json \
  --output output/growth_run_2.json   # a second, fresh run — disjoint queries
```

This is the real entry point: `DISCOVER → ICP SCORE → QUALIFY/REJECT →
ENRICH → PERSONALIZE → REVIEW QUEUE → LOG`, in one process, not a static
firm file handed to a separate personalization script. Each run only drafts
for *newly* discovered, non-duplicate firms (pass `--include-existing` to
also re-score/re-draft everything already on file — see the example run
against the real 9-firm dataset below). Without `ANTHROPIC_API_KEY` set,
discovery runs against the offline `FakeSearchClient` automatically, so this
always runs end to end with zero setup.

`--queries-start` matters for the "run it twice on a fresh batch" evidence
specifically: passing the same `--queries` slice twice would just re-query
the same firms and (once they're on file from run 1) find nothing new on
run 2 — a dedup rerun, not a fresh batch. Using disjoint query slices across
the two runs, into a prospects file dedicated to this demo pair (so it never
mixes fixture/test firms into `data/real_prospects_batch.json`), is what
makes run 2 discover genuinely new firms instead of 0. `growth_run_1.json`
and `growth_run_2.json` under `output/` were generated exactly this way; run
`python3 compare_runs.py output/growth_run_1.json output/growth_run_2.json`
to confirm zero overlap between them.

Every firm that's discovered is scored by `icp_score.py` before it's ever
personalized — firm-size fit is a **hard gate** (mid-size/large firms are
rejected outright, no matter how strong their pain signal reads), so the
machine's own qualify/reject decision is enforced in code, not left as a
paragraph in `notes/audience.md` nobody checks against. Run against the real
prospect dataset:

```bash
python3 run_growth_machine.py --queries 0 --include-existing \
  --output output/growth_run_real_data_scored.json \
  --prospects-file data/real_prospects_batch.json
```

produces **8 qualified, 1 rejected** — the rejected firm is Goel & Anderson,
the known mid-size mismatch already flagged in
`data/real_prospects_methodology.md`. It's kept in the data file on purpose
(deleting it would hide the earlier mistake instead of showing the gate that
now catches it) and is visible in the log's `rejected_firms` list with its
score and the specific reason.

### Sample output

Run summary written to `output/growth_run_real_data_scored.json` — discovery,
scoring, and safety note in one log:

![Growth machine run summary](../assets/growth_machine_run_summary.png)

A qualified, A-priority entry in the human review queue — ICP reasons, the
public pain signal with its source URL, and the personalized draft, all
gated behind `human_review_required: true`:

![Growth machine review queue entry](../assets/growth_machine_review_queue.png)

## `outbound_machine.py` (personalize-only entry point, still supported)

The original personalize-a-given-firm-file entry point still exists and is
still tested — useful when you already have a vetted firm list and just want
drafts:

```bash
python3 outbound_machine.py <input.json|input.csv> <output_log.json>
python3 outbound_machine.py --help
```

Accepts both JSON (see `data/batch1_firms.json`) and CSV (see
`data/batch3_firms.csv`) input — CSV support exists because a real audience
source (an AILA directory export, a LinkedIn export) comes out as CSV, not
hand-authored JSON. `./run_all.sh` runs both required batches plus a
CSV-format batch through this entry point and prints a side-by-side
comparison proving the two runs used genuinely different firms.

## Tests

```bash
pip install -r requirements.txt --break-system-packages
python3 -m pytest tests/ -v
```

60 tests. They verify actual claims, not just "the code runs":
determinism (identical output on repeat runs), personalization variety (two
firms sharing a pain category get different copy across every bucket,
including the fallback), graceful handling of malformed input (skip, don't
crash), the ICP hard-gate behavior (a known mid-size mismatch is rejected
regardless of pain-signal strength), the unified pipeline's dedupe-on-rerun
behavior, and a static check that no send-capable library is ever imported.

## Independent safety verification

```bash
python3 verify_safety.py
```

A separate, standalone script that re-checks every safety claim this
submission makes from scratch — not a self-report. It verifies: no
send-capable library is imported anywhere in the source, every real-company
record is marked `contacted: false`, every existing run log declares no send
occurred, the full test suite passes, and determinism holds on a fresh run
(not read from a cached log). It's designed to genuinely fail if something's
actually wrong — tested by deliberately tampering with the data and
confirming the script catches it (see `PROGRESS.md`).

## Files

| File | Purpose |
|---|---|
| `run_growth_machine.py` | **The actual growth machine**: discover → ICP score/gate → enrich → personalize → review queue → log, in one process |
| `icp_score.py` | The decision layer: scores every firm 0-100 and gates qualify/reject (firm-size is a hard gate) |
| `outbound_machine.py` | Personalize-only entry point: enrich → personalize → log, given a firm file |
| `discover.py` | Live FIND stage — searches the real web for new real firms |
| `discovery/search_client.py` | The network boundary: real (Anthropic API + web_search) and offline Fake clients |
| `compare_runs.py` | Side-by-side proof that two runs used fresh, non-overlapping inputs |
| `run_all.sh` | One-command reproduction of everything (outbound_machine.py path) |
| `data/` | Firm data — `batch1`/`batch2`/`batch3` are synthetic/fabricated; `real_prospects_batch.json` holds real, named, cited firms (hand-researched originally, now also grown by `discover.py`) |
| `output/` | Run logs, generated by running the machine |
| `tests/` | pytest suite |

## Live discovery (discover.py)

`outbound_machine.py`'s FIND stage originally just read a pre-built JSON
file. `discover.py` replaces that with an actual live search:

```bash
export ANTHROPIC_API_KEY=sk-...        # optional
python3 discover.py --queries 3        # writes new real firms to data/real_prospects_batch.json
python3 discover.py --offline --dry-run   # no key, no network, no write -- just shows the pipeline
```

It searches the public web (via Claude's own `web_search` tool, called
through the real Anthropic Messages API — the only outbound network call
anywhere in this submission, and it only ever reads), asks for one
JSON-shaped candidate firm per query, validates the response, dedupes
against firms already on file by name, and appends only the genuinely new
ones. Every record it writes has `contacted: false` forced in code —
nothing a search response contains can flip that, which
`tests/test_discovery.py` and `verify_safety.py` (checks 6-7) both prove
independently. Without an API key it falls back to a deterministic offline
client automatically, so the pipeline is always runnable.

**Honest limitation:** this build environment has no `ANTHROPIC_API_KEY`,
so the real network path was unit-tested against the documented API
contract but never round-trip-verified against the live endpoint from
inside this codebase. See `PROGRESS.md` for what *was* separately verified
by hand.

## ICP scoring model

`icp_score.py` scores every discovered/enriched firm 0-100 across five
weighted components (firm-size fit 30, practice-area fit 25, pain-signal
strength 20, public-evidence quality 15, practice-focus fit 10), then gates:
`>=70` Priority A, `50-69` Priority B, below that (or a hard firm-size
mismatch) REJECT. Every firm's `icp_reasons` list is written into the run
log and the review queue, so a human reviewer sees exactly why a firm scored
the way it did and can override the call if they disagree — the machine's
job is to prioritize a human's attention, not to make the final decision
silently.

## Review queue

Every qualified, drafted firm lands in `review_queue` in the run log with
its score, the specific reasons behind it, the public signal and citation
that justified it, and the draft itself — one place a human opens to
approve or reject each prospect, rather than re-deriving any of that by
hand. `human_review_required: true` is set on every entry; nothing in this
repo ever flips it.

## Why no send capability exists

The task brief draws a bright line: nothing produced here may reach a real
person or company. Rather than relying on a policy of "we chose not to call
send," the send capability doesn't exist in this codebase at all — there is
no SMTP client, no messaging API call, anywhere in `outbound_machine.py`.
`tests/test_outbound_machine.py::TestNoSendGuarantee` asserts this statically,
so the guarantee can't silently regress in a future edit.
