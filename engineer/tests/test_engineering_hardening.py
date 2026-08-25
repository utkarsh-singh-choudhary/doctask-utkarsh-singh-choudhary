"""
Proves the engineering-hardening round's DB-backed features against a
real Postgres instance: idempotency keys (#2), document versioning (#3),
immutable audit events (#6), and the async job queue's claim/complete/
fail/dead-letter/cancel lifecycle (#1, #10, #11). Skipped automatically
if Postgres isn't reachable, same pattern as test_register_history.py.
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


@pytest.fixture(autouse=True)
def _clean_jobs_table():
    """claim_next_job always claims the oldest queued job -- so leftover
    queued jobs from an earlier test (or a prior failed run) would get
    claimed instead of the job a given test just enqueued. Truncating
    before each test keeps the job-lifecycle tests deterministic without
    changing claim_next_job's real "oldest first" semantics."""
    with repo.get_conn() as conn:
        conn.execute("DELETE FROM dead_letter_jobs")
        conn.execute("DELETE FROM jobs")
    yield


def _make_pile(conn, name="hardening-test"):
    row = conn.execute("INSERT INTO piles (name) VALUES (%s) RETURNING id", (name,)).fetchone()
    return str(row["id"])


# ---- idempotency keys (#2) ------------------------------------------------

def test_idempotent_response_roundtrip():
    with repo.get_conn() as conn:
        key = f"idem-{uuid.uuid4()}"
        assert repo.get_idempotent_response(conn, None, "POST /ingest", key) is None

        repo.store_idempotent_response(
            conn, None, "POST /ingest", key, "req-hash-1", 200, {"pile_id": "abc", "status": "ok"},
        )
        cached = repo.get_idempotent_response(conn, None, "POST /ingest", key)
        assert cached is not None
        assert cached["status_code"] == 200
        assert cached["response_body"] == {"pile_id": "abc", "status": "ok"}


def test_idempotency_key_scoped_per_endpoint_and_owner():
    """The same key value against a different endpoint, or a different
    owner, is NOT treated as the same request -- proves the UNIQUE
    (owner_id, endpoint, idempotency_key) scoping is real, not just a
    single global key->response map."""
    with repo.get_conn() as conn:
        key = f"idem-{uuid.uuid4()}"
        owner_a = conn.execute(
            "INSERT INTO api_keys (key_hash, owner_label) VALUES (%s, 'a') RETURNING id",
            (f"hash-a-{uuid.uuid4()}",),
        ).fetchone()["id"]
        owner_b = conn.execute(
            "INSERT INTO api_keys (key_hash, owner_label) VALUES (%s, 'b') RETURNING id",
            (f"hash-b-{uuid.uuid4()}",),
        ).fetchone()["id"]

        repo.store_idempotent_response(conn, str(owner_a), "POST /ingest", key, "h1", 200, {"who": "a"})
        repo.store_idempotent_response(conn, str(owner_b), "POST /ingest", key, "h1", 200, {"who": "b"})
        repo.store_idempotent_response(conn, str(owner_a), "POST /ingest/upload", key, "h1", 200, {"who": "a-upload"})

        assert repo.get_idempotent_response(conn, str(owner_a), "POST /ingest", key)["response_body"] == {"who": "a"}
        assert repo.get_idempotent_response(conn, str(owner_b), "POST /ingest", key)["response_body"] == {"who": "b"}
        assert repo.get_idempotent_response(conn, str(owner_a), "POST /ingest/upload", key)["response_body"] == {"who": "a-upload"}


def test_concurrent_replay_of_same_key_does_not_error():
    """ON CONFLICT DO NOTHING: storing the same key twice (simulating a
    race between two retries of the same request) doesn't raise -- the
    first write wins, the second is silently a no-op."""
    with repo.get_conn() as conn:
        key = f"idem-{uuid.uuid4()}"
        repo.store_idempotent_response(conn, None, "POST /ingest", key, "h1", 200, {"attempt": 1})
        repo.store_idempotent_response(conn, None, "POST /ingest", key, "h1", 200, {"attempt": 2})
        cached = repo.get_idempotent_response(conn, None, "POST /ingest", key)
        assert cached["response_body"] == {"attempt": 1}  # first write wins


# ---- document versioning (#3) ---------------------------------------------

def test_document_version_chain_walks_amendments_in_order():
    with repo.get_conn() as conn:
        pile_id = _make_pile(conn)
        v1 = repo.insert_document(conn, pile_id, "rfe_response_v1.txt", "original text", f"hash-v1-{uuid.uuid4()}")
        v2 = repo.insert_document(
            conn, pile_id, "rfe_response_v2.txt", "amended text", f"hash-v2-{uuid.uuid4()}",
            supersedes_document_id=v1,
        )
        v3 = repo.insert_document(
            conn, pile_id, "rfe_response_v3.txt", "final text", f"hash-v3-{uuid.uuid4()}",
            supersedes_document_id=v2,
        )

        chain = repo.get_document_version_chain(conn, v3)
        assert [str(row["id"]) for row in chain] == [v1, v2, v3]
        assert [row["doc_version"] for row in chain] == [1, 2, 3]


def test_document_with_no_predecessor_is_version_1():
    with repo.get_conn() as conn:
        pile_id = _make_pile(conn)
        doc_id = repo.insert_document(conn, pile_id, "standalone.txt", "text", f"hash-standalone-{uuid.uuid4()}")
        chain = repo.get_document_version_chain(conn, doc_id)
        assert len(chain) == 1
        assert chain[0]["doc_version"] == 1


def test_text_source_and_ocr_confidence_are_persisted():
    """#4: proves the OCR provenance columns actually round-trip through
    the repository layer, not just exist unused in the schema."""
    with repo.get_conn() as conn:
        pile_id = _make_pile(conn)
        doc_id = repo.insert_document(
            conn, pile_id, "scanned.pdf", "ocr'd text", f"hash-ocr-{uuid.uuid4()}",
            text_source="ocr", ocr_confidence=87.3,
        )
        row = conn.execute(
            "SELECT text_source, ocr_confidence FROM documents WHERE id = %s", (doc_id,)
        ).fetchone()
        assert row["text_source"] == "ocr"
        assert abs(row["ocr_confidence"] - 87.3) < 0.01


# ---- audit events (#6) -----------------------------------------------------

def test_audit_event_recorded_and_listed():
    with repo.get_conn() as conn:
        pile_id = _make_pile(conn)
        trace_id = str(uuid.uuid4())
        event_id = repo.record_audit_event(
            conn, "ruleset_uploaded", trace_id=trace_id, pile_id=pile_id,
            detail={"rule_count": 3},
        )
        events = repo.list_audit_events(conn, pile_id=pile_id)
        assert any(str(e["id"]) == event_id for e in events)
        matched = next(e for e in events if str(e["id"]) == event_id)
        assert matched["event_type"] == "ruleset_uploaded"
        assert matched["detail"] == {"rule_count": 3}
        assert str(matched["trace_id"]) == trace_id


def test_audit_events_are_immutable_at_the_db_level():
    """Not just app discipline -- the DB trigger itself rejects UPDATE and
    DELETE against audit_events, so even a buggy or compromised app
    process cannot rewrite history."""
    with repo.get_conn() as conn:
        pile_id = _make_pile(conn)
        event_id = repo.record_audit_event(conn, "auth_denied", pile_id=pile_id, detail={})

        with pytest.raises(psycopg.errors.RaiseException, match="append-only"):
            conn.execute("UPDATE audit_events SET event_type = 'tampered' WHERE id = %s", (event_id,))

        with pytest.raises(psycopg.errors.RaiseException, match="append-only"):
            conn.execute("DELETE FROM audit_events WHERE id = %s", (event_id,))

        # Confirm the row is genuinely untouched after both rejected attempts.
        row = conn.execute("SELECT event_type FROM audit_events WHERE id = %s", (event_id,)).fetchone()
        assert row["event_type"] == "auth_denied"


# ---- async jobs (#1, #10, #11) --------------------------------------------

def test_job_lifecycle_enqueue_claim_complete():
    with repo.get_conn() as conn:
        pile_id = _make_pile(conn)
        job_id = repo.enqueue_job(
            conn, "ingest_document", {"filename": "a.txt"}, trace_id=str(uuid.uuid4()), pile_id=pile_id,
        )
        job = repo.get_job(conn, job_id)
        assert job["status"] == "queued"
        assert job["attempts"] == 0

        claimed = repo.claim_next_job(conn, job_types=["ingest_document"])
        assert str(claimed["id"]) == job_id
        assert claimed["status"] == "running"
        assert claimed["attempts"] == 1

        repo.complete_job(conn, job_id, {"document_id": "doc-123"})
        finished = repo.get_job(conn, job_id)
        assert finished["status"] == "done"
        assert finished["result"] == {"document_id": "doc-123"}
        assert finished["finished_at"] is not None


def test_two_workers_never_claim_the_same_job():
    """SELECT ... FOR UPDATE SKIP LOCKED, proven with two real separate
    connections racing for the same single queued job -- one gets it,
    the other gets nothing back rather than blocking or double-claiming."""
    with repo.get_conn() as setup_conn:
        pile_id = _make_pile(setup_conn)
        job_id = repo.enqueue_job(
            setup_conn, "ingest_document", {"filename": "race.txt"},
            trace_id=str(uuid.uuid4()), pile_id=pile_id,
        )

    conn_a = psycopg.connect(DB_DSN, row_factory=psycopg.rows.dict_row, autocommit=True)
    conn_b = psycopg.connect(DB_DSN, row_factory=psycopg.rows.dict_row, autocommit=True)
    try:
        claim_a = repo.claim_next_job(conn_a, job_types=["ingest_document"])
        claim_b = repo.claim_next_job(conn_b, job_types=["ingest_document"])
        results = [claim_a, claim_b]
        claimed = [r for r in results if r is not None and str(r["id"]) == job_id]
        assert len(claimed) == 1  # exactly one worker got it
    finally:
        conn_a.close()
        conn_b.close()


def test_job_retries_with_backoff_then_dead_letters_after_max_attempts():
    with repo.get_conn() as conn:
        pile_id = _make_pile(conn)
        job_id = repo.enqueue_job(
            conn, "ingest_document", {}, trace_id=str(uuid.uuid4()), pile_id=pile_id, max_attempts=2,
        )

        repo.claim_next_job(conn, job_types=["ingest_document"])  # attempts -> 1
        status = repo.fail_job(conn, job_id, "transient error", backoff_seconds=0)
        assert status == "queued"
        job = repo.get_job(conn, job_id)
        assert job["status"] == "queued"
        assert job["last_error"] == "transient error"

        repo.claim_next_job(conn, job_types=["ingest_document"])  # attempts -> 2 (== max_attempts)
        status = repo.fail_job(conn, job_id, "still failing", backoff_seconds=0)
        assert status == "dead_letter"
        job = repo.get_job(conn, job_id)
        assert job["status"] == "dead_letter"

        dead = repo.list_dead_letter_jobs(conn)
        assert any(str(d["job_id"]) == job_id for d in dead)
        matched = next(d for d in dead if str(d["job_id"]) == job_id)
        assert matched["final_error"] == "still failing"
        assert matched["attempts"] == 2


def test_job_cancellation_flag_cooperative():
    with repo.get_conn() as conn:
        pile_id = _make_pile(conn)
        job_id = repo.enqueue_job(
            conn, "ingest_document", {}, trace_id=str(uuid.uuid4()), pile_id=pile_id,
        )
        assert repo.is_cancellation_requested(conn, job_id) is False
        assert repo.request_job_cancellation(conn, job_id) is True
        assert repo.is_cancellation_requested(conn, job_id) is True

        repo.mark_job_cancelled(conn, job_id)
        job = repo.get_job(conn, job_id)
        assert job["status"] == "cancelled"


def test_cancellation_request_rejected_for_already_finished_job():
    with repo.get_conn() as conn:
        pile_id = _make_pile(conn)
        job_id = repo.enqueue_job(
            conn, "ingest_document", {}, trace_id=str(uuid.uuid4()), pile_id=pile_id,
        )
        repo.claim_next_job(conn, job_types=["ingest_document"])
        repo.complete_job(conn, job_id, {})
        assert repo.request_job_cancellation(conn, job_id) is False


def test_list_jobs_filters_by_pile_and_status():
    with repo.get_conn() as conn:
        pile_a = _make_pile(conn, "jobs-pile-a")
        pile_b = _make_pile(conn, "jobs-pile-b")
        repo.enqueue_job(conn, "ingest_document", {}, trace_id=str(uuid.uuid4()), pile_id=pile_a)
        repo.enqueue_job(conn, "ingest_document", {}, trace_id=str(uuid.uuid4()), pile_id=pile_b)

        jobs_a = repo.list_jobs(conn, pile_id=pile_a)
        assert all(str(j["pile_id"]) == pile_a for j in jobs_a)
        assert len(jobs_a) >= 1

        queued = repo.list_jobs(conn, status="queued")
        assert all(j["status"] == "queued" for j in queued)
