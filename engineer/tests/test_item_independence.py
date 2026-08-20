"""
Proves behavior #3's item-level independence claim through the actual
/piles/{pile_id}/resolve endpoint, not just by reading the SQL: reject
one conflict and approve a second, unrelated one, in the same pile, and
confirm (a) the approved field lands in the register with the right
value and (b) the rejected field never appears in the register at all
-- rejecting one item doesn't block, delay, or otherwise touch the
other. Skipped automatically if Postgres isn't reachable, same as the
other DB-backed tests in this suite.
"""
import os

import psycopg
import pytest
from fastapi.testclient import TestClient

from app.api.main import app
from app.db import repository as repo

DB_DSN = os.environ.get("DOCTASK_DB_DSN", "postgresql://doctask:doctask@localhost:5432/doctask")


def _db_available() -> bool:
    try:
        with psycopg.connect(DB_DSN, connect_timeout=2):
            return True
    except Exception:
        return False


pytestmark = pytest.mark.skipif(not _db_available(), reason="Postgres not reachable")

client = TestClient(app)


def test_rejecting_one_conflict_does_not_block_approving_another():
    with repo.get_conn() as conn:
        pile_row = conn.execute("INSERT INTO piles (name) VALUES ('item-independence-test') RETURNING id").fetchone()
        pile_id = str(pile_row["id"])

        doc_id = repo.insert_document(conn, pile_id, "doc1.txt", "raw text", "hash-item-indep-1")

        # Two independent fields, each already has an existing register
        # value, each now has a conflicting incoming fact -- exactly the
        # shape /resolve is meant to handle.
        salary_existing_fact = repo.insert_fact(conn, pile_id, doc_id, "annual_salary", "100,000", 0, 7, 0.9)
        repo.upsert_register_entry(conn, pile_id, "annual_salary", "100,000", salary_existing_fact,
                                    source_document_id=doc_id, reason="first_value")
        title_existing_fact = repo.insert_fact(conn, pile_id, doc_id, "job_title", "Analyst", 0, 7, 0.9)
        repo.upsert_register_entry(conn, pile_id, "job_title", "Analyst", title_existing_fact,
                                    source_document_id=doc_id, reason="first_value")

        doc2_id = repo.insert_document(conn, pile_id, "doc2.txt", "raw text 2", "hash-item-indep-2")
        salary_incoming_fact = repo.insert_fact(conn, pile_id, doc2_id, "annual_salary", "135,000", 0, 7, 0.9)
        title_incoming_fact = repo.insert_fact(conn, pile_id, doc2_id, "job_title", "Senior Analyst", 0, 14, 0.9)

        salary_conflict_id = repo.insert_conflict(conn, pile_id, "annual_salary", salary_existing_fact, salary_incoming_fact)
        title_conflict_id = repo.insert_conflict(conn, pile_id, "job_title", title_existing_fact, title_incoming_fact)

    # Reject the salary conflict, approve the job_title conflict.
    reject_resp = client.post(
        f"/piles/{pile_id}/resolve",
        json={"item_id": salary_conflict_id, "item_type": "conflict", "decision": "rejected"},
    )
    assert reject_resp.status_code == 200

    approve_resp = client.post(
        f"/piles/{pile_id}/resolve",
        json={"item_id": title_conflict_id, "item_type": "conflict", "decision": "approved"},
    )
    assert approve_resp.status_code == 200

    with repo.get_conn() as conn:
        register = repo.get_register(conn, pile_id)

        # The rejected item's field is untouched: still the original value,
        # never overwritten with the rejected incoming value.
        assert register["annual_salary"]["field_value"] == "100,000"

        # The approved item's field committed the new value, independent
        # of the other conflict's rejection.
        assert register["job_title"]["field_value"] == "Senior Analyst"

        # And the audit trail reflects exactly this: one write for salary
        # (the original), two for job_title (original + approved change).
        salary_timeline = repo.get_register_timeline(conn, pile_id, field_name="annual_salary")
        assert len(salary_timeline) == 1
        title_timeline = repo.get_register_timeline(conn, pile_id, field_name="job_title")
        assert len(title_timeline) == 2
        assert title_timeline[-1]["reason"] == "conflict_approved"
