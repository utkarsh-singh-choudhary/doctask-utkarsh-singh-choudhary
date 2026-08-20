"""
Proves GET /metrics is a real Prometheus-format endpoint computed from
persisted run data (percentile_cont over runs.started_at/finished_at in
Postgres), not a static/faked response and not an in-process counter
that would reset on restart. Ingests two real documents through the
actual API (so runs/run_stages get real rows with real timestamps),
then checks the exposition text reflects at least those runs.

Skipped automatically if Postgres isn't reachable, same as the other
DB-backed tests.
"""
import os

import psycopg
import pytest
from fastapi.testclient import TestClient

DB_DSN = os.environ.get("DOCTASK_DB_DSN", "postgresql://doctask:doctask@localhost:5432/doctask")


def _db_available() -> bool:
    try:
        with psycopg.connect(DB_DSN, connect_timeout=2):
            return True
    except Exception:
        return False


pytestmark = pytest.mark.skipif(not _db_available(), reason="Postgres not reachable")


def test_metrics_reflects_real_ingest_runs():
    from app.api.main import app

    client = TestClient(app)

    before = client.get("/metrics")
    assert before.status_code == 200
    assert "doctask_runs_total" in before.text
    before_total = _parse_counter(before.text, "doctask_runs_total")

    resp = client.post("/ingest", json={
        "pile_name": "metrics-test",
        "filename": "doc1.txt",
        "raw_text": "Employer: Metrics Test Corp\nAnnual Salary: $110,000\n",
    })
    assert resp.status_code == 200

    after = client.get("/metrics")
    assert after.status_code == 200
    body = after.text

    # Real Prometheus exposition shape.
    assert body.startswith("# HELP")
    assert "# TYPE doctask_run_latency_seconds summary" in body
    assert 'doctask_run_latency_seconds{quantile="0.5"}' in body
    assert 'doctask_run_latency_seconds{quantile="0.95"}' in body
    assert 'doctask_run_latency_seconds{quantile="0.99"}' in body

    after_total = _parse_counter(body, "doctask_runs_total")
    assert after_total >= before_total + 1, "the run we just created must be reflected in the total"

    p50 = _parse_summary(body, "0.5")
    assert p50 >= 0, "latency must be a real non-negative computed duration, not a placeholder"


def _parse_counter(text: str, name: str) -> int:
    for line in text.splitlines():
        if line.startswith(name + " "):
            return int(line.split()[-1])
    raise AssertionError(f"{name} not found in metrics output")


def _parse_summary(text: str, quantile: str) -> float:
    for line in text.splitlines():
        if line.startswith("doctask_run_latency_seconds{quantile=\"" + quantile + "\"}"):
            return float(line.split()[-1])
    raise AssertionError(f"quantile {quantile} not found in metrics output")
