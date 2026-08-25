# doctask — SuperDocs Round 2 submission

Two independent tracks, reviewed and hardened against separate
prioritized 15-item lists. **All prioritized review items have been
addressed, with implemented behavior, tests, and explicit documentation
of intentional architectural trade-offs.**

| Track | What it is | Detail | Tests |
|---|---|---|---|
| [`engineer/`](engineer/README.md) | Immigration case-document intelligence system — ingest, classify, extract, reconcile, audit | [Full README + reviewer scorecard](engineer/README.md) | 123 passing |
| [`growth/machine/`](growth/machine/README.md) | Outbound growth machine — discover, score, personalize, human-gated review (never sends) | [Full README + reviewer scorecard](growth/machine/README.md) | 119 passing |

Each README opens with a **reviewer scorecard** — a table mapping every
item from that track's prioritized list to its status and where to
find it in the code — before going into narrative detail. Start there.

## Fastest path to verifying this yourself

```bash
# Engineering track
cd engineer
./scripts/bootstrap.sh          # Postgres + schema + deps + offline suite
make run                        # API on :8000
DOCTASK_DB_DSN=postgresql://doctask:doctask@localhost:5432/doctask \
  python3 -m pytest tests/ -q   # full suite, incl. real-Postgres tests

# Growth track
cd growth/machine
python3 -m pytest tests/ -q     # 119 tests, zero infrastructure needed
python3 verify_safety.py        # independent static proof: no send-capable code exists
python3 run_growth_machine.py --queries 2 --queries-start 0 \
  --prospects-file /tmp/demo.json --output /tmp/demo_run.json
```

Both tracks were verified end-to-end during development, not just
unit-tested in isolation — real Postgres, real Tesseract OCR against a
synthetic scanned document, a real worker process, a real HTML
dashboard rendered from real accumulated run history. Where testing
caught a real bug along the way, it's called out in the relevant
README section rather than quietly fixed and left unmentioned.
