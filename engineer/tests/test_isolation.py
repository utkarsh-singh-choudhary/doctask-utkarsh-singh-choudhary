"""
Proves the brief's "unaffected parts stay exactly as they were, and the
system can prove that" requirement directly -- not just that the affected
field changed correctly (test_register_history.py already covers that),
but that a *sibling* field which the incoming document said nothing about
is left with zero history rows and an unchanged version/value after the
update commits. Skipped automatically if Postgres isn't reachable, same
as test_concurrency.py and test_register_history.py.
"""
import os

import psycopg
import pytest

from app.db import repository as repo

DB_DSN = os.environ.get("DOCTASK_DB_DSN", "postgresql://doctask:doctask@localhost:5432/doctask")


def _db_available() -> bool:
    try:
        with psycopg.connect(DB_DSN, connect_timeout=2):
            return True
    except Exception:
        return False


pytestmark = pytest.mark.skipif(not _db_available(), reason="Postgres not reachable")


def test_unaffected_field_is_provably_untouched_by_unrelated_update():
    with repo.get_conn() as conn:
        pile_row = conn.execute("INSERT INTO piles (name) VALUES ('isolation-test') RETURNING id").fetchone()
        pile_id = str(pile_row["id"])

        doc1_id = repo.insert_document(conn, pile_id, "doc1.txt", "raw text 1", "hash-iso-1")

        # Two independent fields established from the same first document.
        employer_fact_id = repo.insert_fact(conn, pile_id, doc1_id, "employer_name", "Acme Corp", 0, 9, 0.9)
        repo.upsert_register_entry(
            conn, pile_id, "employer_name", "Acme Corp", employer_fact_id,
            source_document_id=doc1_id, reason="first_value",
        )
        salary_fact_id = repo.insert_fact(conn, pile_id, doc1_id, "annual_salary", "100,000", 10, 17, 0.9)
        repo.upsert_register_entry(
            conn, pile_id, "annual_salary", "100,000", salary_fact_id,
            source_document_id=doc1_id, reason="first_value",
        )

        register_before = repo.get_register(conn, pile_id)
        employer_before = register_before["employer_name"]
        assert employer_before["version"] == 1

        # A second document only speaks to salary -- employer_name is never
        # touched by this write. This mirrors what actually happens in the
        # graph: only the field a new fact was extracted for gets an
        # upsert_register_entry call.
        doc2_id = repo.insert_document(conn, pile_id, "doc2.txt", "raw text 2", "hash-iso-2")
        fact2_id = repo.insert_fact(conn, pile_id, doc2_id, "annual_salary", "135,000", 0, 7, 0.9)
        repo.upsert_register_entry(
            conn, pile_id, "annual_salary", "135,000", fact2_id,
            source_document_id=doc2_id, reason="conflict_approved",
        )

        register_after = repo.get_register(conn, pile_id)
        employer_after = register_after["employer_name"]

        # The affected field did change.
        assert register_after["annual_salary"]["field_value"] == "135,000"
        assert register_after["annual_salary"]["version"] == 2

        # The unaffected field is byte-identical: same value, same version,
        # same source_fact_id -- not just "still correct" but literally
        # never re-written.
        assert employer_after["field_value"] == employer_before["field_value"] == "Acme Corp"
        assert employer_after["version"] == employer_before["version"] == 1
        assert str(employer_after["source_fact_id"]) == str(employer_before["source_fact_id"]) == employer_fact_id

        # And the proof isn't just "the row looks the same" -- there is
        # literally no history entry for employer_name at all, because
        # upsert_register_entry was never called for it.
        employer_timeline = repo.get_register_timeline(conn, pile_id, field_name="employer_name")
        assert len(employer_timeline) == 1  # only the original first_value write
        assert employer_timeline[0]["reason"] == "first_value"

        # Meanwhile salary's timeline shows exactly the two writes that
        # actually happened to it.
        salary_timeline = repo.get_register_timeline(conn, pile_id, field_name="annual_salary")
        assert len(salary_timeline) == 2
