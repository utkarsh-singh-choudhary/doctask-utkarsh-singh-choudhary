"""
#1: Async job/worker architecture.

app/api/main.py's write endpoints used to do LLM/graph work inline in
the request path -- fine for a demo, but it means a slow extraction call
holds an HTTP connection open, and a crash mid-request loses the work
with no record it was ever attempted. This worker is a separate process
that polls the jobs table (app/db/repository.py's claim_next_job, using
SELECT ... FOR UPDATE SKIP LOCKED) and actually does the work, so an
enqueueing endpoint can return immediately with a job_id instead.

Run it with:  python -m app.worker.run_worker
Multiple instances of this process can run concurrently and safely --
that's the entire point of FOR UPDATE SKIP LOCKED (proven in
tests/test_engineering_hardening.py::test_two_workers_never_claim_the_same_job
and, for this module specifically, tests/test_worker.py).

No external broker (Redis/Celery/RabbitMQ): this sandbox's network
egress allowlist doesn't include one, and a durable DB-backed queue is a
legitimate, common architecture at this job volume. Documented as a
real scaling trade-off (a single Postgres instance eventually becomes
the bottleneck a dedicated broker wouldn't be), not a shortcut.
"""
from __future__ import annotations

import os
import signal
import sys
import time
import traceback

from psycopg_pool import ConnectionPool
from langgraph.checkpoint.postgres import PostgresSaver

from app.db import repository as repo
from app.core import ingest_service
from app.graph.build import build_graph
from app import observability

POLL_INTERVAL_SECONDS = float(os.environ.get("DOCTASK_WORKER_POLL_SECONDS", "1"))
JOB_TYPES = ["ingest_document", "ingest_file"]

_shutdown_requested = False


def _handle_shutdown(signum, frame):
    global _shutdown_requested
    _shutdown_requested = True
    observability.log("worker_shutdown_requested", signal=signum)


def _backoff_seconds_for_attempt(attempt: int) -> float:
    """Same exponential-backoff shape as LLMClient's own retry (#10),
    applied at the job level: a job that failed once waits 2s before
    being reclaimed, twice waits 4s, etc, capped at 60s."""
    return min(2 ** attempt, 60.0)


def _build_graph_once():
    pool = ConnectionPool(conninfo=repo.DB_DSN, min_size=1, max_size=5, kwargs={"autocommit": True})
    checkpointer = PostgresSaver(pool)
    checkpointer.setup()
    return build_graph(checkpointer)


def _run_one_job(conn, graph, job: dict) -> dict:
    """Executes exactly one job's work. Returns the result dict on
    success; raises on failure so the caller's try/except drives
    fail_job's retry/dead-letter logic -- this function itself has no
    opinion about retries, only about doing the work once."""
    job_type = job["job_type"]
    payload = job["payload"]

    if repo.is_cancellation_requested(conn, str(job["id"])):
        # #11: cooperative cancellation, checked at the one safe boundary
        # this worker has -- before starting the job's actual work. True
        # mid-instruction preemption isn't attempted, same honest
        # constraint the graph's own checkpoint-boundary resumability
        # already documents elsewhere in this project.
        repo.mark_job_cancelled(conn, str(job["id"]), result={"cancelled": True})
        observability.log("job_cancelled_before_start", job_id=str(job["id"]))
        return {"cancelled": True}

    if job_type == "ingest_document":
        return ingest_service.run_ingest(
            conn, graph,
            payload.get("pile_id"), payload.get("pile_name"),
            payload["filename"], payload["raw_text"],
            owner_id=payload.get("owner_id"),
        )
    if job_type == "ingest_file":
        import base64
        content = base64.b64decode(payload["content_base64"])
        return ingest_service.run_ingest_from_file(
            conn, graph,
            payload.get("pile_id"), payload.get("pile_name"),
            payload["filename"], content,
            owner_id=payload.get("owner_id"),
            supersedes_document_id=payload.get("supersedes_document_id"),
        )
    raise ValueError(f"unknown job_type: {job_type}")


def run_worker_loop(max_iterations: int | None = None, graph=None) -> int:
    """The poll loop. max_iterations bounds it for tests (run N poll
    cycles and return instead of looping forever); a real deployment
    calls this with max_iterations=None via __main__ below. graph can be
    injected for tests (e.g. a graph built against a test DSN); if not
    given, one is built lazily on first use against repo.DB_DSN.
    Returns the number of jobs actually reached a terminal state (done +
    dead_letter + cancelled), for tests/monitoring to assert against."""
    processed = 0
    iterations = 0

    while not _shutdown_requested:
        if max_iterations is not None and iterations >= max_iterations:
            break
        iterations += 1

        with repo.get_conn() as conn:
            job = repo.claim_next_job(conn, job_types=JOB_TYPES)
            if job is None:
                if max_iterations is not None:
                    continue  # tests: don't actually sleep, just spin the bounded loop
                time.sleep(POLL_INTERVAL_SECONDS)
                continue

            if graph is None:
                graph = _build_graph_once()

            job_id = str(job["id"])
            with observability.trace_scope(str(job["trace_id"])):
                observability.log("job_claimed", job_id=job_id, job_type=job["job_type"], attempts=job["attempts"])
                try:
                    result = _run_one_job(conn, graph, job)
                    if result.get("cancelled"):
                        # _run_one_job already called mark_job_cancelled --
                        # don't let complete_job's status='done' clobber it.
                        processed += 1
                    else:
                        repo.complete_job(conn, job_id, result)
                        repo.record_audit_event(
                            conn, "job_completed", trace_id=str(job["trace_id"]),
                            owner_id=str(job["owner_id"]) if job["owner_id"] else None,
                            pile_id=str(job["pile_id"]) if job["pile_id"] else None,
                            subject_id=job_id, detail={"job_type": job["job_type"]},
                        )
                        observability.log("job_completed", job_id=job_id)
                        processed += 1
                except Exception as e:  # noqa: BLE001 -- any failure in job work must be
                    # caught here so one bad job can't kill the worker process and
                    # strand every other queued job behind it.
                    error_text = f"{e}\n{traceback.format_exc()[-2000:]}"
                    status = repo.fail_job(
                        conn, job_id, error_text,
                        backoff_seconds=_backoff_seconds_for_attempt(job["attempts"]),
                    )
                    observability.log("job_failed", job_id=job_id, resulting_status=status, error=str(e))
                    if status == "dead_letter":
                        repo.record_audit_event(
                            conn, "job_dead_lettered", trace_id=str(job["trace_id"]),
                            owner_id=str(job["owner_id"]) if job["owner_id"] else None,
                            pile_id=str(job["pile_id"]) if job["pile_id"] else None,
                            subject_id=job_id, detail={"job_type": job["job_type"], "error": str(e)},
                        )
                        processed += 1

    return processed


if __name__ == "__main__":
    signal.signal(signal.SIGTERM, _handle_shutdown)
    signal.signal(signal.SIGINT, _handle_shutdown)
    observability.log("worker_started", poll_interval_seconds=POLL_INTERVAL_SECONDS, job_types=JOB_TYPES)
    run_worker_loop()
    observability.log("worker_stopped")
    sys.exit(0)
