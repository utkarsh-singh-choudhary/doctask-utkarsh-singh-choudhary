"""
Proves behavior #9 (two runs on the same pile stay two runs) at the
mechanism level: two independent psycopg connections (standing in for
two independent worker processes) contend for the same pile_id's
advisory lock. This is deterministic -- no timing race, unlike trying
to catch two HTTP requests colliding mid-flight -- because we hold the
lock open on one connection while explicitly asserting the second
connection is refused it.

Requires a live Postgres (DOCTASK_DB_DSN); skipped automatically if
unreachable, so the offline suite (test_graph_behaviors.py) still runs
with zero infra.
"""
import os
import uuid

import psycopg
import pytest

DB_DSN = os.environ.get("DOCTASK_DB_DSN", "postgresql://doctask:doctask@localhost:5432/doctask")


def _db_available() -> bool:
    try:
        with psycopg.connect(DB_DSN, connect_timeout=2) as c:
            return True
    except Exception:
        return False


pytestmark = pytest.mark.skipif(not _db_available(), reason="Postgres not reachable")


def test_second_connection_is_refused_lock_held_by_first():
    pile_id = str(uuid.uuid4())

    conn_a = psycopg.connect(DB_DSN, autocommit=True)
    conn_b = psycopg.connect(DB_DSN, autocommit=True)
    try:
        locked_a = conn_a.execute(
            "SELECT pg_try_advisory_lock(hashtext(%s)) AS locked", (pile_id,)
        ).fetchone()[0]
        assert locked_a is True, "first connection should acquire the lock uncontested"

        locked_b = conn_b.execute(
            "SELECT pg_try_advisory_lock(hashtext(%s)) AS locked", (pile_id,)
        ).fetchone()[0]
        assert locked_b is False, "second connection must be refused while the first holds the lock"

        # release A, confirm B can now acquire it -- proves this is a real
        # contention signal, not a permanently-broken lock call
        conn_a.execute("SELECT pg_advisory_unlock(hashtext(%s))", (pile_id,))
        locked_b_retry = conn_b.execute(
            "SELECT pg_try_advisory_lock(hashtext(%s)) AS locked", (pile_id,)
        ).fetchone()[0]
        assert locked_b_retry is True, "lock must become available immediately after release"

        conn_b.execute("SELECT pg_advisory_unlock(hashtext(%s))", (pile_id,))
    finally:
        conn_a.close()
        conn_b.close()


def test_different_piles_never_contend():
    pile_a, pile_b = str(uuid.uuid4()), str(uuid.uuid4())
    conn = psycopg.connect(DB_DSN, autocommit=True)
    try:
        locked_a = conn.execute("SELECT pg_try_advisory_lock(hashtext(%s))", (pile_a,)).fetchone()[0]
        locked_b = conn.execute("SELECT pg_try_advisory_lock(hashtext(%s))", (pile_b,)).fetchone()[0]
        assert locked_a is True and locked_b is True
        conn.execute("SELECT pg_advisory_unlock(hashtext(%s))", (pile_a,))
        conn.execute("SELECT pg_advisory_unlock(hashtext(%s))", (pile_b,))
    finally:
        conn.close()
