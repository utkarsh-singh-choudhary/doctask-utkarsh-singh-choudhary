# TASK.md — How to Work With This Repo

This is the growth-task deliverable for the SuperDocs Round 2 GTM/Growth
Engineer round.

## Structure

- `machine/` — the Task 1 outbound growth machine (code + synthetic data + logs)
- `notes/audience.md` — Task 1, Part 1: audience research
- `piece/cold_email_sequence.md` — Task 1, Part 3: the produced artifact
- `measurement/numbers.md` — Task 1, Part 4: honest measurement page
- `task3-use-cases/use_cases.md` — Task 3: ten use cases and buyers
- `clip/clip_script.md` — script for the assigned clip (LaTeX in feature)
- `questions/submission_answers.md` — answers to the submission form's five questions
- `task4/write_up.md` — one-page write-up for the demo video
- `PROGRESS.md` — running log of assumptions and decisions

## Safety invariant (do not remove)

`machine/outbound_machine.py` has no send-capable code path. Any future edit
to this file must preserve that: the machine drafts and logs only. This is
load-bearing for the task's compliance rules, not a style choice.

## Running the machine

**One command (recommended for a first look):**
```
cd machine
./run_all.sh
```
Runs batch 1, batch 2, a CSV-format batch, and a comparison report proving
the two required runs used non-overlapping firms — all in under a second.

**Manual, per-batch:**
```
cd machine
python3 outbound_machine.py data/batch1_firms.json output/batch1_run_log.json
python3 outbound_machine.py data/batch2_firms.json output/batch2_run_log.json
python3 outbound_machine.py data/batch3_firms.csv output/batch3_run_log.json
```

Run `python3 outbound_machine.py --help` for CLI options (e.g. `--quiet`).
Accepts JSON or CSV input.

## Running the tests

```
cd machine
pip install -r requirements.txt --break-system-packages   # if not already installed
python3 -m pytest tests/ -v
```

119 tests cover: enrichment accuracy, graceful handling of malformed firm
records (skip-not-crash), discovery, ICP scoring, personalization variety
across every pain tag including the fallback bucket (two firms sharing a
tag get different copy, never guaranteed-identical), determinism
(identical output on repeat runs against the same input), CSV input
parsing, dashboard generation, reweighting, review decisions, and the
no-send guarantee (static check that no send-capable library is ever
imported).

## Independent safety verification

```
cd machine
python3 verify_safety.py
```

Re-checks every safety claim from scratch (no send-capable imports, every
real firm marked uncontacted, every log's safety declaration, the full test
suite, and fresh determinism) rather than asking anyone to trust this
document. See `machine/README.md` for details.
