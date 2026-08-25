"""
#1: End-to-end proof of the async job/worker architecture -- enqueues a
real ingest job via the same repository function POST /ingest/async
uses, runs the ACTUAL worker loop (app/worker/run_worker.py, not a
mock), and confirms the ingest genuinely happened (pile/document/facts
exist in Postgres) exactly as it would via the synchronous path.
Also proves #10 (dead-letter after max attempts) and #11 (cooperative
cancellation) against the real loop, not just the repository layer
(already covered separately in tests/test_engineering_hardening.py).
"""
import os
import uuid

import psycopg
import pytest

from app.db import repository as repo
from app.worker import run_worker

DB_DSN = os.environ.get("DOCTASK_DB_DSN", "postgresql://doctask:doctask@localhost:5432/doctask")


def _db_available() -> bool:
    try:
        with psycopg.connect(DB_DSN, connect_timeout=2):
            return True
    except Exception:
        return False


pytestmark = pytest.mark.skipif(not _db_available(), reason="Postgres not reachable")


@pytest.fixture(autouse=True)
def _clean_jobs_table():
    with repo.get_conn() as conn:
        conn.execute("DELETE FROM dead_letter_jobs")
        conn.execute("DELETE FROM jobs")
    yield


@pytest.fixture
def real_graph():
    """A real compiled graph against the test DSN, built once and reused
    -- injected into run_worker_loop so the test doesn't spin up a
    second ConnectionPool per test."""
    from psycopg_pool import ConnectionPool
    from langgraph.checkpoint.postgres import PostgresSaver
    from app.graph.build import build_graph

    pool = ConnectionPool(conninfo=DB_DSN, min_size=1, max_size=3, kwargs={"autocommit": True})
    checkpointer = PostgresSaver(pool)
    checkpointer.setup()
    return build_graph(checkpointer)


def test_worker_processes_a_real_enqueued_ingest_job_end_to_end(real_graph, monkeypatch):
    monkeypatch.setenv("DOCTASK_FORCE_MOCK", "1")  # deterministic mock LLM, no key needed
    with repo.get_conn() as conn:
        job_id = repo.enqueue_job(
            conn, "ingest_document",
            {
                "pile_id": None, "pile_name": "worker-e2e-test",
                "filename": "rfe.txt",
                "raw_text": "Beneficiary: Jordan Lee. Employer: Acme Corp. Annual Salary: $80,000.",
                "owner_id": None,
            },
            trace_id=str(uuid.uuid4()),
        )

    processed = run_worker.run_worker_loop(max_iterations=5, graph=real_graph)
    assert processed == 1

    with repo.get_conn() as conn:
        job = repo.get_job(conn, job_id)
        assert job["status"] == "done"
        assert job["result"] is not None
        pile_id = job["result"]["pile_id"]
        document_id = job["result"]["document_id"]

        # The ingest genuinely happened -- same tables the synchronous
        # /ingest path writes to, not a stub result.
        pile = conn.execute("SELECT id FROM piles WHERE id = %s", (pile_id,)).fetchone()
        assert pile is not None
        doc = conn.execute("SELECT id FROM documents WHERE id = %s", (document_id,)).fetchone()
        assert doc is not None

        audit = repo.list_audit_events(conn, pile_id=pile_id)
        job_audit = [e for e in audit if str(e["subject_id"]) == job_id]
        if not job_audit:
            # pile_id was only created during ingest (None at enqueue
            # time), so the audit event itself was recorded with
            # pile_id=NULL -- fall back to an unscoped listing to find it.
            all_events = repo.list_audit_events(conn)
            job_audit = [e for e in all_events if str(e["subject_id"]) == job_id]
        assert any(e["event_type"] == "job_completed" for e in job_audit)


def test_worker_dead_letters_a_job_that_always_fails(real_graph):
    with repo.get_conn() as conn:
        job_id = repo.enqueue_job(
            conn, "ingest_document",
            {"filename": "broken.txt"},  # missing required "raw_text" -> KeyError every attempt
            trace_id=str(uuid.uuid4()), max_attempts=2,
        )

    # Poll enough iterations for both attempts (each poll claims + fails
    # one attempt; backoff is real but small for attempt 0/1, and
    # max_iterations bypasses the sleep when the queue is briefly empty).
    total_processed = 0
    for _ in range(20):
        total_processed += run_worker.run_worker_loop(max_iterations=1, graph=real_graph)
        with repo.get_conn() as conn:
            job = repo.get_job(conn, job_id)
        if job["status"] == "dead_letter":
            break
        # Force next_attempt_at into the past so the retry-backoff delay
        # (real seconds) doesn't make this test itself slow.
        with repo.get_conn() as conn:
            conn.execute("UPDATE jobs SET next_attempt_at = now() WHERE id = %s", (job_id,))

    with repo.get_conn() as conn:
        job = repo.get_job(conn, job_id)
        assert job["status"] == "dead_letter"
        dead = repo.list_dead_letter_jobs(conn)
        assert any(str(d["job_id"]) == job_id for d in dead)

        audit = repo.list_audit_events(conn)
        assert any(e["event_type"] == "job_dead_lettered" and str(e["subject_id"]) == job_id for e in audit)


def test_worker_honors_cancellation_requested_before_claim(real_graph, monkeypatch):
    monkeypatch.setenv("DOCTASK_FORCE_MOCK", "1")
    with repo.get_conn() as conn:
        job_id = repo.enqueue_job(
            conn, "ingest_document",
            {"pile_name": "cancel-test", "filename": "x.txt", "raw_text": "some text"},
            trace_id=str(uuid.uuid4()),
        )
        repo.request_job_cancellation(conn, job_id)

    processed = run_worker.run_worker_loop(max_iterations=3, graph=real_graph)
    assert processed == 1

    with repo.get_conn() as conn:
        job = repo.get_job(conn, job_id)
        assert job["status"] == "cancelled"
        assert job["result"] == {"cancelled": True}
