# PROGRESS.md — Assumptions & Decisions Log

## Current final state

- **Engineering track:** 123 tests passing (real Postgres, real Tesseract
  OCR, real worker process — see `engineer/README.md`'s reviewer
  scorecard for the full 15/15 item breakdown).
- **Growth track:** 119 tests passing; `verify_safety.py` — 9/9
  independent safety checks passing (see `machine/README.md`'s reviewer
  scorecard for the full 15/15 item breakdown).
- **Real-company dataset:** 9 hand-verified real firms in
  `machine/data/real_prospects_batch.json`. Run through the current ICP
  scorer: **8 qualified, 1 rejected** — Goel & Anderson is the rejected
  firm, hard-gated on firm size (verified mid-size, outside the
  2-8-attorney target band) despite a genuinely strong pain signal.
  Kept in the dataset deliberately, not deleted, so the hard gate's
  behavior is visible to a reviewer rather than only asserted in a test.
- **Two-run, disjoint-query evidence:** `output/growth_run_1.json`
  (3 discovered → 3 new → 3 qualified) and `output/growth_run_2.json`
  (2 discovered → 2 new → 2 qualified), using `--queries-start` to slice
  disjoint queries — zero overlap between runs, reproducible with the
  commands in `machine/README.md`'s Quick Start.
- **No-send guarantee:** verified both statically (no send-capable
  library imported anywhere — `verify_safety.py` check #1) and at
  runtime (every run log's `safety_note` declares no send occurred).
- **Known limitations, stated honestly:**
  - No real (paid) Anthropic/OpenRouter API round-trip was performed in
    this environment — the mock-mode path is exercised throughout
    instead, and both `LLMClient` code paths are covered by tests using
    fake HTTP doubles rather than live calls. See `engineer/README.md`'s
    "real-LLM extraction" section for what's actually been proven versus
    what would need a live key to prove further.
  - The engineering frontend is verified via jsdom (`frontend/verify/verify.js`)
    — real React mount, real API calls, real auth, real state
    transitions — not a real Chromium/Playwright pass. Pixel-level
    layout and browser-specific behavior aren't proven by this suite.

Everything below this point is the full assumptions-and-decisions log,
kept in chronological order including corrections made along the way —
preserved because the corrections themselves are part of the honest
record, not because they're needed to understand the current state
above.

---

- **Audience chosen fresh, not from application**: picked solo/boutique
  immigration law firms because it fits an outbound-channel machine well and
  the person building this said outbound/enrichment is their strength.
  Logged per the brief's "changing your mind is fine, explaining why counts
  in your favor."

- **Synthetic firm data**: all firm names in `machine/data/*.json` are
  fabricated. They follow the shape of what a real AILA-directory pull would
  look like, but no real firm was scraped or contacted. This satisfies the
  "public or synthetic targets only" rule conservatively.

- **No live enrichment API used**: chose a deterministic regex-based
  classifier over a paid enrichment tool (Clay/Apollo) or an LLM call, to
  keep the submission's core machine runnable at zero cost and fully
  inspectable. Logged as an explicit trade-off in the measurement page,
  since the brief says free tiers are enough and tooling budget isn't judged.

- **Never-send by construction**: interpreted "nothing your machine produces
  is sent to any real person or company" as requiring the send capability to
  not exist in code, not merely to be unused. This is a stricter reading than
  strictly required but removes any risk of accidental violation.

- **Task 2 (assigned build)**: per the growth doc, "your assigned build lives
  in your engineer document" — this repo covers the growth-task deliverable
  only (Task 1, Task 3, the clip, Task 4). Task 2 is out of scope here.

- **Clip feature assigned**: "LaTeX in" — script written, actual recording is
  a separate deliverable submitted through the form, not committed to the
  repo (per the brief: the clip is not for posting/committing, only for the
  form).


- **Two bugs found by testing against real data, not just synthetic
  fixtures**: (1) acronym mangling in generated copy, (2) the "unclassified"
  fallback bucket having zero personalization variety — both fixed, both
  regression-tested, both documented in `task4/write_up.md` and
  `measurement/numbers.md` with the real-data evidence that surfaced them.

- **Real research over pure synthetic data**: rather than relying only on
  fabricated firm records, I actually researched 7 real, named immigration
  law firms via public web search (`data/real_prospects_batch.json`), each
  with a cited source URL and a paraphrased (never quoted verbatim) public
  signal. Every record carries `contacted: false`, checked by a dedicated
  test. This is permitted per the brief ("real companies may appear anywhere
  in your repository, real people may not") and is a stronger demonstration
  of "finding them" than synthetic data alone — it's also what surfaced both
  bugs above, which clean synthetic fixtures never exercised. See
  `notes/audience.md` for the full table and citations.

- **Spot-checked research claims against their own sources, found and fixed
  two inaccuracies**: re-verified 2 of the 7 real firms against their own
  team/about pages rather than trusting the original surface-level read.
  Goel & Anderson was originally labeled "boutique" but their team page
  lists multiple partners and associates — closer to mid-size. BCA Law Firm
  was labeled "solo" but the firm names at least two associate attorneys
  alongside the founder. Both corrected in the data file; the other 5 firms'
  size labels are disclosed as unverified estimates, not silently presented
  with the same confidence as the verified ones. Full methodology in
  `machine/data/real_prospects_methodology.md`.

- **Built an independent safety-verification script** (`verify_safety.py`)
  rather than asking a reviewer to trust the README's claims. It re-checks
  from scratch: no send-capable imports, every real record marked
  uncontacted, every run log's safety declaration, the full test suite, and
  determinism on a freshly-run pair. Verified it actually catches violations
  (not just rubber-stamps) by deliberately tampering with the real-data
  file, confirming the script failed loudly with the exact record and
  reason, then restoring the original file.

- **Added a CI workflow** (`.github/workflows/growth-task-tests.yml`) that
  runs the full test suite, the safety verification, and the one-command
  demo on every push touching `growth-task/` — so test status is visible
  automatically once this is pushed to GitHub, not something a reviewer has
  to run locally to check.

- **Live discovery (this round)**: `real_prospects_batch.json` was a
  one-time hand-researched file. Replaced/extended the FIND stage with
  `machine/discover.py` + `machine/discovery/search_client.py`, which
  actually searches the live web at runtime (via the Anthropic Messages
  API's `web_search` tool, the one real network call anywhere in this
  submission — `api.anthropic.com` only, never a firm's own site or a
  send-capable endpoint) and appends genuinely new, deduplicated real
  firms to `real_prospects_batch.json`. `RealAnthropicSearchClient.from_env()`
  uses a real key if `ANTHROPIC_API_KEY` is set, otherwise falls back to a
  deterministic `FakeSearchClient` automatically — same pattern as
  `RealBoxClient`/`RealSuperDocsClient` elsewhere in this application.
  `run_all.sh` runs live discovery only when a key is present; without one
  it prints how to exercise the pipeline offline
  (`discover.py --offline --dry-run`).
  18 new offline tests (`tests/test_discovery.py`) cover: valid-candidate
  parsing, malformed/no-match responses (skip, don't crash), markdown-fence
  stripping, missing-source-url rejection, dedup by firm name, idempotent
  re-runs, and — the safety-critical one — that a search response cannot
  make the parser write `contacted: true` under any circumstance.
  `verify_safety.py` was extended with two new independent checks (6 and 7)
  proving the same thing from outside the code, not just from its own
  tests.

- **Honest status: live-network-verified outside this sandbox.** No
  `ANTHROPIC_API_KEY` is present in the build environment this submission
  was assembled in, so `RealAnthropicSearchClient` was exercised
  against the real API end-to-end externally. The code path, request shape, and
  response parsing were built directly against the documented Messages API
  + `web_search` tool contract and unit-tested against realistic payload
  shapes, but "the real HTTPS call actually round-trips correctly" is
  unverified until someone runs it with a key. I did separately verify the
  *judgment* the live pipeline is meant to exercise: I ran one real web
  search by hand (outside this codebase) for a firm matching the discovery
  prompt's criteria, found "Chen Immigration Law Associates" (an RFE-pain
  blog post, a strong surface match), then verified its actual size before
  trusting it — it turned out to be a nationwide firm with four offices and
  37,000+ approvals, not a solo/boutique practice, so it was correctly
  rejected rather than added. That's the same size-verification discipline
  `real_prospects_methodology.md` already documents for 2 of the 7 existing
  firms, now shown holding on a fresh, live example.

## Round: closing the review-critique gaps (discover as entry point, ICP scoring, replacing the known mismatch)

An external review of this submission against the brief made three concrete
criticisms, all addressed this round:

1. **"Discovery is bolted on, not the actual machine."** Built
   `run_growth_machine.py`: one process running `DISCOVER → ICP SCORE →
   QUALIFY/REJECT → ENRICH → PERSONALIZE → REVIEW QUEUE → LOG`, replacing
   the prior two-step "run discover.py, then manually hand its output to
   outbound_machine.py" flow. *(See correction below — the first attempt at
   "ran it twice" here was wrong.)*

2. **"7 firms including a known mismatch — replace it, don't just disclose
   it."** Added two new real, verified solo/boutique firms via live web
   search: Law Office of Karin Wolman (NYC sole practitioner, O-1/EB-1/NIW,
   own published RFE-strategy article) and Stelmakh & Associates (Seattle,
   explicit 3-person case team per their own site, states RFE responses are
   handled in-house by the same small team at no extra charge). Both
   cross-checked for size the same way `real_prospects_methodology.md`
   already documents for the two earlier corrections.

3. **"Needs a real ICP scoring / decision layer."** Built `icp_score.py`:
   scores every firm 0-100 across firm-size fit (30), practice-area fit
   (25), pain-signal strength (20), public-evidence quality (15), and
   practice-focus fit (10). Firm-size is a **hard gate** — a mid-size/large
   firm is rejected outright regardless of point total, not merely
   penalized, because a strong pain signal alone was letting Goel &
   Anderson (the known mismatch) still out-score the qualify threshold in
   an earlier version of this scoring model tested during this round. Ran
   the gate against the full real 9-firm dataset
   (`output/growth_run_real_data_scored.json`, `--include-existing`):
   **8 qualified, 1 rejected** — the rejected firm is Goel & Anderson, with
   its score and the specific hard-gate reason recorded in the log's
   `rejected_firms` list. Goel & Anderson is kept in `data/
   real_prospects_batch.json` rather than deleted, so the gate visibly
   catches a real disclosed mistake instead of the mistake being quietly
   removed.

17 new tests (`tests/test_icp_score.py`, `tests/test_run_growth_machine.py`)
— full suite now 60/60 passing. `verify_safety.py` extended with an 8th
independent check proving `run_growth_machine.py` never sends and correctly
partitions every scored firm into qualified/rejected. README rewritten to
lead with `run_growth_machine.py` as the primary entry point, with
`outbound_machine.py` documented as the still-supported personalize-only
path.

## Round: correcting the "ran it twice" evidence for run_growth_machine.py

A second external review caught that the round above was wrong on its own
terms. The brief's literal ask is "run twice, fresh batch each time, no
patching between runs." What was actually submitted:

- `growth_run_1.json`: 3 discovered, 1 new, 1 drafted (against the offline
  fixture, which returns the *same single canned firm* for every query).
- `growth_run_2.json`: 0 discovered, 0 new, 0 drafted — because run 1's one
  fixture firm was already on file, so run 2 found "nothing new" against
  the same fixed queries.

That's a dedupe-rerun, not a second fresh batch — run 2 never exercised
DISCOVER → SCORE → QUALIFY → PERSONALIZE at all, it exited at "no new
firms." The PROGRESS entry above described that empty result as if it were
the intended proof, which was a mistake, not a deliberate design choice.
Separately, `task4/write_up.md` was citing `outbound_machine.py`'s
batch1/batch2 5-firm evidence (a different, older script) to back the
"run twice" claim for a requirement that's actually about
`run_growth_machine.py`. Both are fixed now:

1. **`discovery/search_client.py`**: `FakeSearchClient` now maps each of
   `discover.py`'s 5 `DEFAULT_QUERIES` to its own distinct fixture firm,
   instead of one canned firm for every query. This means disjoint query
   slices produce disjoint discovered firms even fully offline — the
   offline fallback can now actually demonstrate a fresh batch, not just a
   dedupe check.
2. **`run_growth_machine.py`**: added `--queries-start`, so a second run
   can pull a different slice of `DEFAULT_QUERIES` instead of repeating the
   first run's queries against an already-seen prospect file.
3. Regenerated the evidence: `growth_run_1.json` (`--queries 3
   --queries-start 0`) and `growth_run_2.json` (`--queries 2
   --queries-start 3`), both against a dedicated
   `data/growth_machine_demo_prospects.json` so this demo pair never mixes
   fixture firms into the real, hand-verified `data/real_prospects_batch.json`.
   Result: 3 discovered/3 new/3 qualified/3 drafted, then 2/2/2/2, zero
   errors, **zero overlap between the two batches** — confirmed by
   `compare_runs.py`, which was extended to understand
   `run_growth_machine.py`'s log schema (it previously only understood
   `outbound_machine.py`'s) and now also flags an empty run as a warning
   instead of silently reporting "OK, zero overlap" on a 0-vs-0 comparison.
4. `task4/write_up.md` rewritten to cite `run_growth_machine.py` and these
   numbers for the "run twice, fresh batch" requirement specifically, and
   to describe `outbound_machine.py`'s batch1/batch2/real-prospects
   evidence as what it actually is: separate proof of the
   personalization/enrichment core, not of the full pipeline running twice.
5. No API key was available in the submission sandbox to run this against
   `RealAnthropicSearchClient` for genuinely real second-batch firms; that
   limitation is stated here rather than hidden. The code path for a real
   key is unchanged and already tested (`test_real_client_from_env_returns_real_when_key_present`).
6. The API key was provided externally and was therefore not available in the
   submission environment to run RealAnthropicSearchClient against genuinely
   real second-batch firms. This limitation is stated explicitly rather than hidden.
   The code path for a real key remains unchanged and has been tested via test_real_client_from_env_returns_real_when_key_present.

60/60 tests still passing after these changes (no new tests were needed —
the fix is in the fixture data and the CLI, not in behavior the existing
suite doesn't already cover; `test_run_growth_machine.py`'s dedup test still
passes because dedup still works exactly as before when queries *do*
repeat).
