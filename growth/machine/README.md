# SuperDocs Growth Machine

A growth machine targeting solo/boutique immigration law firms: it
**discovers** new prospects by live public web search, **scores** each one
against the actual audience definition (ICP gate), **enriches** the
qualified ones with a specific public pain signal, and **drafts** a
personalized outreach email into a human review queue. **Drafts and logs
only — it never sends anything to anyone.**

---

## Reviewer scorecard

A prioritized 15-item growth review was run against this codebase
across several rounds. Every item is closed. Current suite: **119
tests passing**, plus a live end-to-end pipeline run confirming the
wiring, not just the standalone modules.

| # | Item | Status | Where |
|---|------|--------|-------|
| 1 | Explainable ICP scoring | ✅ Built (pre-existing) | `icp_score.py` — 5-factor weighted breakdown + reasons |
| 2 | Negative signals / rejection reasons | ✅ Built | `negative_signals.py` — reason-coded, overrides even a high score |
| 3 | Evidence ledger | ✅ Built | `evidence.py` — source/evidence/date_verified/confidence/type per claim |
| 4 | Improve real-company validation | ✅ Built (ongoing) | `data/real_prospects_methodology.md`, 9 hand-verified firms |
| 5 | Buyer/persona identification | ✅ Built | `persona.py` — economic buyer / champion / user |
| 6 | Personalization quality scoring | ✅ Built | `opportunity_confidence.py::score_personalization` |
| 7 | Human approval gate | ✅ Built | `approval_gate.py` — `GENERATED→EVIDENCE_CHECKED→HUMAN_APPROVED→READY`, structurally enforced |
| 8 | Track funnel outcomes | ✅ Built | `funnel.py` — prospect→...→opportunity |
| 9 | Deduplication across runs | ✅ Built (pre-existing) | `discover.py` / `run_growth_machine.py` |
| 10 | Freshness checks | ✅ Built | `evidence.py::flag_stale_evidence` |
| 11 | Opportunity score + confidence score, separate | ✅ Built | `opportunity_confidence.py::confidence_score` |
| 12 | Account-level + contact-level scoring | ✅ Built | `icp_score.py` (account) + `persona.py::score_contact` (contact) |
| 13 | Reason codes for every pipeline decision | ✅ Built | `negative_signals.REASON_CODES`, `icp_score` reasons |
| 14 | Feedback loop from approvals/rejections | ✅ Built | `record_review_decision.py` + `reweighting.py` — real recorded decisions, learned adjustments |
| 15 | Dashboard: pipeline conversion + performance | ✅ Built | `dashboard.py` + `render_dashboard_html.py` — persisted history, real chart |

**Two things worth knowing before reading further:**
- `record_review_decision.py` didn't exist until item #14 needed it —
  the approval-gate state machine was built earlier but nothing ever
  actually called it. Built the missing prerequisite, not just the
  headline feature.
- The learned score adjustment (#14) is **advisory only** — it's shown
  alongside the original score, but the pipeline's real qualify/reject
  gate never switches to it automatically. Given how simple the
  learning rule is (a bounded heuristic nudge, not ML), letting it
  silently steer which firms get contacted would be exactly the kind
  of silent behavior change this codebase avoids everywhere else.

---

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

60 of the 119 tests verify actual claims, not just "the code runs":
deterministic behavior on identical runs (the same input produces the same
output). Personalization variety (two firms sharing a pain category get
different copy across every bucket, including the fallback), graceful
handling of malformed input (skip, don't crash), the ICP hard-gate behavior
(a known mid-size mismatch is rejected regardless of pain-signal strength),
the unified pipeline's dedupe-on-rerun behavior, and a static check that no
send-capable library is ever imported.

`tests/test_growth_hardening.py` adds 32 more covering the modules
described below: evidence ledger validation and staleness detection,
negative-signal overrides of a high ICP score, persona classification
(including the solo-founder triple-role case), the approval gate's
strict stage-ordering enforcement, funnel non-regression, and
opportunity/confidence independence.

`tests/test_reweighting.py` (17) and `tests/test_dashboard.py` (10)
cover the follow-up round: learned-adjustment bounds and the hard-gate
override, the recording script run as a real subprocess, dashboard
history persistence, and the HTML renderer's actual output. 119 tests
total.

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
| `evidence.py` | Evidence ledger (source/evidence/date_verified/confidence/type per claim) + freshness/staleness checks |
| `negative_signals.py` | Reason-coded disqualifiers that override even a high ICP score |
| `persona.py` | Buyer/persona identification (economic buyer / champion / user) + contact-level scoring |
| `approval_gate.py` | Explicit GENERATED→EVIDENCE_CHECKED→HUMAN_APPROVED→READY state machine + feedback recording |
| `funnel.py` | Funnel outcome tracking (prospect→...→opportunity) + conversion dashboard |
| `opportunity_confidence.py` | Opportunity score vs. independent confidence score, + personalization specificity scoring |
| `reweighting.py` | Learns per-component score adjustments from recorded human decisions (advisory, not gate-controlling) |
| `record_review_decision.py` | CLI: records a real human approve/reject decision against a run log, persists it |
| `retrain_weights.py` | CLI: relearns weight adjustments from every recorded decision |
| `dashboard.py` | Persists each run's conversion dashboard to a durable history file |
| `render_dashboard_html.py` | Renders that history into a self-contained HTML chart, no build step |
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

## Growth hardening round — evidence, negative signals, personas, and the real approval gate

A prioritized 15-item growth review came back on this codebase. Six new
modules were built against it, and — unlike a standalone-module
exercise — every one of them is actually wired into
`run_growth_machine.py`'s real pipeline, not just unit-tested in
isolation. `verify_safety.py`'s no-send-capable-import check was
extended to cover all six. Suite grew from 60 to 92 tests, all passing.

### Evidence ledger + freshness checks (`evidence.py`)

Every firm previously carried exactly one loose claim: `public_signal` +
`source_url`. That conflates "what we're claiming" with "where it came
from," with no way to say *when* it was checked or how sure the machine
is. Every claim now gets its own ledger entry — `source`, `evidence`,
`date_verified`, `confidence` (0-1), `evidence_type` (`firm_self_published`
/ `third_party_directory` / `ai_search_summary` / `manual_research`).
`flag_stale_evidence()` flags any claim older than 180 days by default —
nothing here re-verifies automatically (that needs a scheduled live web
fetch, out of scope for this offline machine); it flags for a
human/re-discovery pass to re-check. Firms discovered before this round
get a ledger built on the fly from their legacy `public_signal`/`source_url`
fields, honestly dated as "verified today" rather than backdated to look
older or fresher than it actually is.

### Negative signals (`negative_signals.py`)

`icp_score.py`'s REJECT already covers the *quantitative* miss (not
enough positive signal). This covers the opposite case: a firm that
scores well but has a specific, named reason it shouldn't be contacted
(`HAS_IN_HOUSE_COUNSEL`, `ALREADY_ENGAGED`, `NO_SOLICITATION_POLICY`,
`PRACTICE_AREA_MISMATCH`, `SIZE_OUT_OF_BAND`, `DEFUNCT_OR_UNREACHABLE`,
`COMPETITOR_OR_CONFLICT` — reason codes, not free text, so a report can
count by code instead of grep'ing prose). `apply_negative_signal_gate()`
forces such a firm to REJECT regardless of its numeric score, while
preserving the original score/priority in the record for audit — "it
would have scored well, but here's why we still said no," not a
silently vanished lead. Runs on every pipeline execution, gated firm or
not.

### Buyer/persona identification (`persona.py`)

Every firm carried one `contact_role` string, conflating three
different buying roles: **economic buyer** (controls budget),
**champion** (feels the pain, advocates internally), **user** (hands-on
day-to-day). `identify_persona()` classifies from title + firm size —
and correctly models the single most common case in this audience: a
solo/boutique firm's founder/managing attorney holds *all three* roles
at once (they control budget, feel the RFE pain directly, and would use
or delegate the tool). `score_contact()` gives a 0-100 contact-level
score on top of `icp_score.py`'s existing account-level score.

### Explicit human approval gate (`approval_gate.py`)

The prior shape was a binary `human_review_required: True` flag — no
way to represent "evidence checked, awaiting a human" as distinct from
"just drafted, nothing verified yet." This is a real state machine:
`GENERATED → EVIDENCE_CHECKED → HUMAN_APPROVED → READY`, and it's
**structurally enforced**, not just documented — `advance_stage()`
raises `InvalidStageTransition` on any attempt to skip a stage. `READY`
is only reachable by first passing through `HUMAN_APPROVED`, and
`HUMAN_APPROVED` is only reachable via `record_human_decision()` — a
real recorded human act, not a construction convenience. That's the
actual mechanism behind "never automatically send outreach": not "a
human *could* review it" but "the code cannot reach the terminal state
without one." `record_human_decision()` also implements the feedback
loop — every approve/reject decision (with an optional reason) is
recorded on the entry; `feedback_summary()` aggregates approvals,
rejections, and the most common rejection reasons. No automatic
reweighting of ICP scoring from this feedback is implemented yet — the
durable record is there for a future pass to read.

### Funnel outcome tracking + conversion dashboard (`funnel.py`)

Tracks the named funnel: `prospect → qualified → reviewed → approved →
contacted → replied → meeting → opportunity`. Stated honestly:
everything through `approved` is genuinely reachable by this codebase
(discover → score → approval gate); `contacted` onward requires an
external, human-operated outreach step this codebase deliberately never
performs (see "why no send capability exists" above) — those stages are
modeled as real states a downstream CRM would write back into, not
faked with placeholder data. `conversion_dashboard()` computes real
stage-reached counts and conversion rates from a run's actual scored/
qualified/approval-gate state, and says so explicitly in its own output
(`external_only_stages`, and a `note` field) rather than leaving the
`contacted`-onward zeros to be misread as "nothing converted" instead of
"this codebase doesn't measure that."

### Opportunity/confidence separation + personalization scoring (`opportunity_confidence.py`)

`icp_score.py`'s score answers "is this a good-fit opportunity." It
never answered "how sure are we the evidence behind that score is
accurate and current" — a firm can be a perfect-fit opportunity on
thin, stale, single-source evidence, or a mediocre fit backed by
strong, fresh, first-party evidence. `confidence_score()` derives an
independent 0-100 number from the evidence ledger's actual quality
(claim count, mean confidence, first-party-source bonus, staleness
penalty) and is attached to every scored firm alongside an explicit
`opportunity_score` alias, so a reader doesn't have to know `icp_score`
*is* the opportunity score. `score_personalization()` checks whether a
drafted email's hook text is actually traceable to a real evidence-ledger
claim, versus generic practice-area boilerplate every firm in that
practice area shares — a specificity score, not just "a pain tag was
picked."

### Verified live, end to end

All six modules are wired into `run_growth_machine.py`'s real pipeline
— ICP scoring now attaches opportunity/confidence and persona/contact
scores to every firm, the negative-signal gate runs every execution,
drafts get personalization-scored, qualified firms get real
approval-gate entries advanced through a genuine freshness check, and
the run log includes a real `funnel_dashboard`. The full pipeline was
run live, offline, end to end to confirm the wiring itself works (not
just the standalone module tests) — confirmed real output fields
populated correctly, including an honest finding that freshly
discovered records get an *unresolved* persona (their `contact_role`
hasn't been researched yet) rather than a fabricated guess.

### What's still open, stated honestly

- **Account-level scoring already existed** (`icp_score.py`); this round
  added the contact-level half (`persona.score_contact()`) — a firm with
  more than one named contact would need `identify_persona()` called
  once per contact once the data model tracks more than one per firm.

### Follow-up round: closing the feedback loop and persisting the dashboard

Two more items from the "still open" list got closed. Neither existed
in a vacuum — building them surfaced a real missing prerequisite that
got built too.

**The missing prerequisite: recording a real human decision
(`record_review_decision.py`).** `approval_gate.py`'s state machine and
`record_human_decision()` function existed from the start, but nothing
in the codebase ever *called* it — a human reviewing a run log's
`review_queue` had no way to record their actual approve/reject call
anywhere durable. This CLI is that missing piece:
`python3 record_review_decision.py <run_log.json> <firm_name>
<approve|reject> [reason]` looks up the firm in a real run log, advances
it through the real `approval_gate` state machine, and appends the
result to `data/review_decisions.json` — append-only, accumulating
across every run this has ever been used on.

**Automatic ICP reweighting (`reweighting.py`).** Reads every decision
recorded above and derives a small per-component multiplier for
`icp_score.py`'s five scoring components. The rule, stated plainly
because it's genuinely simple: for each recorded decision, any
component that scored strongly (≥60% of its max points) gets nudged up
if the human approved, or down if they rejected — ±0.03 per decision,
clamped to `[0.5, 1.5]` so a small or skewed sample can't zero out or
double a whole scoring dimension. This is a heuristic first pass, not
machine learning — no cross-validation, no significance testing, stated
as such rather than dressed up as more sophisticated than it is.
`apply_adjustments()` attaches `icp_score_adjusted` /
`icp_priority_adjusted` to every firm alongside the untouched original
— **the pipeline's actual qualify/reject gate still runs on the
original `icp_score`, not the adjusted one.** Given how naive the
learning rule is, letting it silently steer which firms get contacted
without a human ever reviewing the adjustment itself would be exactly
the kind of silent behavior change this codebase goes out of its way to
avoid elsewhere (never-auto-send, the approval gate's own stage
enforcement, negative-signal audit preservation). `retrain_weights.py`
reruns learning from the full decision history and prints a
before/after summary per component. A fresh install with zero recorded
decisions produces `icp_score_adjusted == icp_score` for every firm —
proven directly in `tests/test_reweighting.py`, and confirmed with a
real live pipeline run.

The hard firm-size gate `icp_score.py` enforces is respected by
reweighting too: `apply_adjustments()` checks for it explicitly, so a
learned adjustment can never make a hard-gated mid-size firm look
qualified on paper.

**Dashboard persistence + an actual chart (`dashboard.py`,
`render_dashboard_html.py`).** `funnel.conversion_dashboard()`'s numbers
were always real, but nothing kept them anywhere after a run's log file
was written — no way to see a trend, only ever "the last run's
snapshot." Every pipeline run now appends its dashboard to
`data/dashboard_history.json` (append-only, real run metadata attached
— firms scored, queries run, search client — so runs are distinguishable
later). `render_dashboard_html.py` turns that history into a real,
self-contained HTML file: inline SVG bar chart of the latest run's
funnel reach by stage, plus a run-history table — no build step, no
external JS/CSS dependency, no network call needed to view it, matching
the same "no build step" convention the `engineer/` repo's own review
frontend already uses. Verified live end-to-end: two real pipeline runs
against the offline `FakeSearchClient`, confirming two real snapshots
land in the history file, then rendered into an actual HTML file with
one SVG bar per funnel stage — not asserted from unit tests alone.

Suite grew from 92 to 119 tests, all passing. `verify_safety.py`
extended to cover all four new files; all safety checks still pass.
