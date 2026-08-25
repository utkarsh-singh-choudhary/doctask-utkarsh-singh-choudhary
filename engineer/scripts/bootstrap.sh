#!/usr/bin/env bash
# One-command bootstrap: fresh clone -> working system.
#   ./scripts/bootstrap.sh
#
# What it does, in order:
#   1. starts Postgres (with pgvector) via docker compose
#   2. waits for it to report healthy
#   3. installs Python dependencies
#   4. applies the schema (idempotent -- safe to re-run)
#   5. runs the offline test suite (no API key needed) to prove the
#      clone actually works before you touch anything
#
# After this finishes: `make run` starts the API on :8000,
# `make mcp` starts the MCP server on stdio.
set -euo pipefail
cd "$(dirname "$0")/.."

USE_DOCKER=true
if ! command -v docker >/dev/null 2>&1; then
  USE_DOCKER=false
fi

if [ "$USE_DOCKER" = true ]; then
  echo "==> Starting Postgres (docker compose)..."
  docker compose up -d db

  echo "==> Waiting for Postgres to be healthy..."
  for i in $(seq 1 30); do
    status="$(docker compose ps db --format '{{.Health}}' 2>/dev/null || true)"
    if [ "$status" = "healthy" ]; then
      echo "    Postgres is healthy."
      break
    fi
    sleep 1
    if [ "$i" = "30" ]; then
      echo "Postgres did not become healthy in time. Check 'docker compose logs db'." >&2
      exit 1
    fi
  done
else
  echo "==> docker not found -- falling back to a local Postgres instance."
  echo "    Expecting a Postgres server reachable at localhost:5432 with a"
  echo "    'doctask'/'doctask' user and 'doctask' database already created,"
  echo "    and the pgvector extension installed (e.g. 'apt install postgresql-16-pgvector'"
  echo "    on Debian/Ubuntu, or the pgvector Homebrew formula on macOS)."
  echo "    See README.md 'Running without Docker' for the exact commands"
  echo "    this repository was validated against."
  if ! pg_isready -h localhost -p 5432 -U doctask >/dev/null 2>&1; then
    echo "Postgres is not reachable at localhost:5432. See README.md 'Running without Docker'." >&2
    exit 1
  fi
fi

echo "==> Installing Python dependencies..."
pip install --break-system-packages -q -r requirements.txt

echo "==> Applying schema (idempotent)..."
export PGPASSWORD=doctask
psql -h localhost -U doctask -d doctask -f app/db/schema.sql -v ON_ERROR_STOP=1 -q
psql -h localhost -U doctask -d doctask -f app/db/schema_v2.sql -v ON_ERROR_STOP=1 -q

echo "==> Running offline test suite (no API key required)..."
DOCTASK_FORCE_MOCK=1 python3 -m pytest tests/test_graph_behaviors.py -q

echo ""
echo "==> Bootstrap complete."
echo "    Run the API:          make run"
echo "    Run the MCP server:   make mcp"
echo "    Run all tests:        make test    (includes DB-backed tests)"
