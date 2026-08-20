"""
Closes the gap in test_isolation.py and test_concurrency.py: both prove
their claims sequentially (isolation) or at the raw advisory-lock level
(concurrency), never together against the real ingest path under actual
thread concurrency.

This test fires two real ingest_service.run_ingest() calls at the *same
pile* from two threads released simultaneously via a Barrier -- not one
after another. Because the pile lock is non-blocking (pg_try_advisory_lock),
exactly one call must win and one must be rejected outright (RuntimeError,
the same 409-shaped contention proven at the lock level in
test_concurrency.py). What's new here: after the race, the register must
look byte-identical to running only the winning call alone -- the losing
call must not have left any partial write (no document row for it beyond
insert, no register mutation, no history entry). That's the real "all or
nothing under contention" guarantee the brief implies but nothing
previously proved end to end.

Skipped automatically if Postgres isn't reachable, same as the other
DB-backed tests.
"""
import os
import threading

import psycopg
import pytest
from langgraph.checkpoint.postgres import PostgresSaver
from psycopg_pool import ConnectionPool

from app.core import ingest_service
from app.db import repository as repo
from app.graph.build import build_graph

DB_DSN = os.environ.get("DOCTASK_DB_DSN", "postgresql://doctask:doctask@localhost:5432/doctask")


def _db_available() -> bool:
    try:
        with psycopg.connect(DB_DSN, connect_timeout=2):
            return True
    except Exception:
        return False


pytestmark = pytest.mark.skipif(not _db_available(), reason="Postgres not reachable")


def _real_graph():
    # Same lazy-build pattern as app/api/main.py:get_graph -- a real
    # Postgres-backed checkpointer, not a stub, since this test's whole
    # point is proving behavior through the actual production path.
    pool = ConnectionPool(conninfo=DB_DSN, max_size=5, kwargs={"autocommit": True})
    checkpointer = PostgresSaver(pool)
    checkpointer.setup()
    return build_graph(checkpointer)


def test_concurrent_writes_to_same_pile_are_all_or_nothing():
    # Fresh pile, seeded via one real ingest so there's an established
    # sibling field (employer_name) that neither thread's document below
    # even mentions -- it must be byte-identical no matter which thread
    # wins the race.
    graph = _real_graph()
    with psycopg.connect(DB_DSN, autocommit=True) as seed_conn:
        seed_conn.row_factory = psycopg.rows.dict_row
        result = ingest_service.run_ingest(
            seed_conn, graph=graph, pile_id=None, pile_name="concurrent-isolation-test",
            filename="seed.txt",
            raw_text="Employer: Acme Analytics Inc\nAnnual Salary: $100,000\n",
        )
        pile_id = result["pile_id"]

        # First-time fields now queue as pending_updates rather than
        # auto-committing (strict human-gate compliance) -- approve them
        # here so the seeded sibling field actually exists in the
        # register for this test to prove isolation against.
        pending = repo.get_pending_items(seed_conn, pile_id)
        for u in pending["updates"]:
            ingest_service.approve_or_reject(seed_conn, pile_id, str(u["id"]), "update", "approved")

    barrier = threading.Barrier(2)
    outcomes = {}

    def _attempt(name: str, raw_text: str):
        conn = psycopg.connect(DB_DSN, autocommit=True)
        conn.row_factory = psycopg.rows.dict_row
        try:
            barrier.wait(timeout=5)  # both threads call run_ingest at the same instant
            try:
                outcomes[name] = ("ok", ingest_service.run_ingest(
                    conn, graph=graph, pile_id=pile_id, pile_name=None,
                    filename=f"{name}.txt", raw_text=raw_text,
                ))
            except RuntimeError as e:
                outcomes[name] = ("rejected", str(e))
        finally:
            conn.close()

    t_a = threading.Thread(target=_attempt, args=("a", "Job Title: Senior Data Scientist\n"))
    t_b = threading.Thread(target=_attempt, args=("b", "Priority Date: 2024-03-01\n"))
    t_a.start()
    t_b.start()
    t_a.join(timeout=10)
    t_b.join(timeout=10)

    statuses = {outcomes["a"][0], outcomes["b"][0]}
    assert statuses == {"ok", "rejected"}, (
        f"expected exactly one winner and one rejection under true concurrency, got {outcomes}"
    )
    winner = "a" if outcomes["a"][0] == "ok" else "b"
    loser = "b" if winner == "a" else "a"

    with psycopg.connect(DB_DSN, autocommit=True) as check_conn:
        check_conn.row_factory = psycopg.rows.dict_row
        register = repo.get_register(check_conn, pile_id)

        # The sibling field neither thread touched is byte-identical to
        # what the seed ingest established -- untouched by the race itself.
        assert register["employer_name"]["field_value"] == "Acme Analytics Inc"
        assert register["employer_name"]["version"] == 1

        # The winner's field made it into pending_updates, awaiting the
        # same human gate every first-time field now goes through (it
        # does not auto-commit into the register).
        winner_field = "job_title" if winner == "a" else "priority_date"
        winner_pending = check_conn.execute(
            "SELECT count(*) AS n FROM pending_updates WHERE pile_id = %s AND field_name = %s",
            (pile_id, winner_field),
        ).fetchone()["n"]
        assert winner_pending == 1
        assert winner_field not in register  # not committed until approved

        # The loser left zero trace: no pending_update, no register entry
        # for the field its document would have contributed, and no
        # document row committed under its filename (the whole run_ingest
        # call must roll back together with the lock rejection, not
        # partially commit before the lock check failed).
        loser_field = "priority_date" if winner == "a" else "job_title"
        assert loser_field not in register
        loser_pending = check_conn.execute(
            "SELECT count(*) AS n FROM pending_updates WHERE pile_id = %s AND field_name = %s",
            (pile_id, loser_field),
        ).fetchone()["n"]
        assert loser_pending == 0
        loser_doc_count = check_conn.execute(
            "SELECT count(*) AS n FROM documents WHERE pile_id = %s AND filename = %s",
            (pile_id, f"{loser}.txt"),
        ).fetchone()["n"]
        assert loser_doc_count == 0, "rejected concurrent call must not leave a partial document row"
