"""
Proves the strict human-gate fix: a first-time field extracted during
ingest must NOT appear in the register until a human (or the machine
MCP surface acting on a human's behalf) explicitly approves it. Before
this fix, uncontested first-time facts auto-committed straight into the
register during ingest -- a real gap against the brief's literal
requirement that "before the final output is committed, a person
reviews what the system intends to do." Skipped automatically if
Postgres isn't reachable, same as the other DB-backed tests.
"""
import os

import psycopg
import pytest
from fastapi.testclient import TestClient

from app.api.main import app
from app.core import ingest_service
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


def test_first_time_field_does_not_auto_commit_and_requires_approval():
    resp = client.post("/ingest", json={
        "pile_name": "strict-gate-test",
        "filename": "petition.txt",
        "raw_text": "Employer: Gate Test Corp\nAnnual Salary: $120,000\n",
    })
    assert resp.status_code == 200
    body = resp.json()
    pile_id = body["pile_id"]
    assert body["updates_awaiting_approval"] >= 1

    with repo.get_conn() as conn:
        # Not committed yet -- the register must be empty for this
        # brand-new pile even though facts were extracted.
        register = repo.get_register(conn, pile_id)
        assert register == {}

        pending = repo.get_pending_items(conn, pile_id)
        assert len(pending["updates"]) == body["updates_awaiting_approval"]
        employer_update = next(u for u in pending["updates"] if u["field_name"] == "employer_name")

    # Approve exactly one field via the real HTTP endpoint (same path
    # both the human UI and the MCP tool use).
    approve_resp = client.post(
        f"/piles/{pile_id}/resolve",
        json={"item_id": str(employer_update["id"]), "item_type": "update", "decision": "approved"},
    )
    assert approve_resp.status_code == 200

    with repo.get_conn() as conn:
        register = repo.get_register(conn, pile_id)
        assert register["employer_name"]["field_value"] == "Gate Test Corp"
        # The salary field was never approved -- still not in the register.
        assert "annual_salary" not in register

        timeline = repo.get_register_timeline(conn, pile_id, field_name="employer_name")
        assert len(timeline) == 1
        assert timeline[0]["reason"] == "first_value"


def test_rejected_first_time_field_never_reaches_register():
    with repo.get_conn() as conn:
        pile_row = conn.execute(
            "INSERT INTO piles (name) VALUES ('strict-gate-reject-test') RETURNING id"
        ).fetchone()
        pile_id = str(pile_row["id"])
        doc_id = repo.insert_document(conn, pile_id, "doc.txt", "raw", "hash-strict-gate-reject")
        fact_id = repo.insert_fact(conn, pile_id, doc_id, "job_title", "Analyst", 0, 7, 0.9)
        update_id = repo.insert_pending_update(conn, pile_id, "job_title", fact_id, run_id=None)
        result = ingest_service.approve_or_reject(conn, pile_id, update_id, "update", "rejected")
        assert result["status"] == "rejected"

    with repo.get_conn() as conn:
        register = repo.get_register(conn, pile_id)
        assert "job_title" not in register
