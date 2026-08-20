#!/usr/bin/env bash
# One-command reproduction of both required runs, plus the comparison report.
# Per the brief: "the machine must actually run, end to end, and then run
# again on a fresh batch." This script is that proof, runnable by a stranger
# with zero setup beyond Python 3.10+.
set -euo pipefail
cd "$(dirname "$0")"

echo "Running batch 1..."
python3 outbound_machine.py data/batch1_firms.json output/batch1_run_log.json

echo ""
echo "Running batch 2 (fresh batch, different firms)..."
python3 outbound_machine.py data/batch2_firms.json output/batch2_run_log.json

echo ""
echo "Running batch 3 (CSV input, proves the machine isn't hardcoded to one file format)..."
python3 outbound_machine.py data/batch3_firms.csv output/batch3_run_log.json

echo ""
echo "Running the real-prospects batch (actual researched firms, cited sources, never contacted)..."
python3 outbound_machine.py data/real_prospects_batch.json output/real_prospects_run_log.json

if [ -n "${ANTHROPIC_API_KEY:-}" ]; then
  echo ""
  echo "ANTHROPIC_API_KEY set -- running live discovery (searches the real web)..."
  python3 discover.py --queries 3
  echo "Re-running the real-prospects batch in case discovery found new firms..."
  python3 outbound_machine.py data/real_prospects_batch.json output/real_prospects_run_log.json
else
  echo ""
  echo "ANTHROPIC_API_KEY not set -- skipping live discovery (offline demo: 'python3 discover.py --offline --dry-run' shows the pipeline without a key)."
fi

echo ""
echo "Comparing batch 1 vs batch 2..."
python3 compare_runs.py output/batch1_run_log.json output/batch2_run_log.json

echo ""
echo "Done. See output/*.json for full logs. No messages were sent at any point."
