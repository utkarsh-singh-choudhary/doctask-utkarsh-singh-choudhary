"""
Proves the brief's explicit requirement -- "at any moment the system
can answer: what changed, when, and because of which source" -- at
the repository layer, against a real Postgres instance. Skipped
automatically if Postgres isn't reachable, same as test_concurrency.py.
"""
import os
import uuid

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


def test_register_history_records_first_value_then_conflict_resolution():
    with repo.get_conn() as conn:
        pile_row = conn.execute("INSERT INTO piles (name) VALUES ('history-test') RETURNING id").fetchone()
        pile_id = str(pile_row["id"])

        doc1_id = repo.insert_document(conn, pile_id, "doc1.txt", "raw text 1", "hash-history-1")
        doc2_id = repo.insert_document(conn, pile_id, "doc2.txt", "raw text 2", "hash-history-2")

        fact1_id = repo.insert_fact(conn, pile_id, doc1_id, "annual_salary", "100,000", 0, 7, 0.9)
        repo.upsert_register_entry(
            conn, pile_id, "annual_salary", "100,000", fact1_id,
            source_document_id=doc1_id, reason="first_value",
        )

        fact2_id = repo.insert_fact(conn, pile_id, doc2_id, "annual_salary", "110,000", 0, 7, 0.9)
        repo.upsert_register_entry(
            conn, pile_id, "annual_salary", "110,000", fact2_id,
            source_document_id=doc2_id, reason="conflict_approved",
        )

        timeline = repo.get_register_timeline(conn, pile_id, field_name="annual_salary")

        assert len(timeline) == 2
        assert timeline[0]["old_value"] is None
        assert timeline[0]["new_value"] == "100,000"
        assert timeline[0]["reason"] == "first_value"
        assert timeline[0]["source_filename"] == "doc1.txt"

        assert timeline[1]["old_value"] == "100,000"
        assert timeline[1]["new_value"] == "110,000"
        assert timeline[1]["reason"] == "conflict_approved"
        assert timeline[1]["source_filename"] == "doc2.txt"
        # ordering is genuinely chronological, not insertion-order-by-luck
        assert timeline[0]["changed_at"] <= timeline[1]["changed_at"]

        # current register state matches the LATEST timeline entry, not
        # some independently-tracked value that could drift from it
        register = repo.get_register(conn, pile_id)
        assert register["annual_salary"]["field_value"] == timeline[-1]["new_value"]
