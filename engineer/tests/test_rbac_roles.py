"""
#5: RBAC role distinctions beyond ownership. Proves live, via real
TestClient requests with real minted keys of each role, that:
  - a viewer key can read but every mutating endpoint 403s it
  - a reviewer key can resolve conflicts/cancel jobs but still can't ingest
  - an admin key can do everything
  - role checks are layered ON TOP of ownership checks, not instead of
    them (a reviewer-role key for tenant A still 404s on tenant B's pile,
    same as before this round -- role never bypasses tenant isolation)
Deliberately never sets DOCTASK_DISABLE_AUTH, same pattern as
test_rate_limiting.py / test_multi_tenant_isolation.py.
"""
import os

import psycopg
import pytest
from fastapi.testclient import TestClient

from app.api import auth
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


@pytest.fixture(autouse=True)
def _auth_enabled(monkeypatch):
    monkeypatch.delenv("DOCTASK_DISABLE_AUTH", raising=False)


def _make_key(owner_label: str, role: str) -> tuple[str, str]:
    raw_key, key_hash = auth.generate_api_key()
    with repo.get_conn() as conn:
        owner_id = repo.create_api_key(conn, owner_label, key_hash, role=role)
        # Generous rate limit so RBAC tests aren't incidentally 429'd.
        conn.execute(
            "UPDATE api_keys SET rate_limit_per_minute = 1000, tokens_remaining = 1000 WHERE id = %s",
            (owner_id,),
        )
    return raw_key, owner_id


def test_viewer_can_read_but_not_create_a_pile():
    raw_key, _ = _make_key("rbac-viewer", role="viewer")
    headers = {"X-API-Key": raw_key}

    r = client.post("/piles", params={"name": "should be blocked"}, headers=headers)
    assert r.status_code == 403
    assert "viewer" in r.json()["detail"]

    r2 = client.get("/metrics", headers=headers)
    assert r2.status_code == 200  # reads still work


def test_viewer_cannot_ingest():
    raw_key, owner_id = _make_key("rbac-viewer-ingest", role="viewer")
    with repo.get_conn() as conn:
        pile_id = repo.create_pile(conn, "viewer test pile", owner_id)
    headers = {"X-API-Key": raw_key}

    r = client.post("/ingest", json={"pile_id": pile_id, "filename": "x.txt", "raw_text": "some text"}, headers=headers)
    assert r.status_code == 403


def test_reviewer_can_resolve_but_not_ingest():
    raw_key, owner_id = _make_key("rbac-reviewer", role="reviewer")
    with repo.get_conn() as conn:
        pile_id = repo.create_pile(conn, "reviewer test pile", owner_id)
    headers = {"X-API-Key": raw_key}

    ingest_attempt = client.post(
        "/ingest", json={"pile_id": pile_id, "filename": "x.txt", "raw_text": "some text"}, headers=headers,
    )
    assert ingest_attempt.status_code == 403

    # Reviewer CAN reach the resolve endpoint's role gate (may still 400 on
    # a made-up item_id -- that's a different, expected failure mode, not
    # a 403; proves the role check passed and a downstream check took over).
    # Reviewer CAN reach the resolve endpoint's role gate (uses 'rejected'
    # so the downstream code path doesn't try to look up a real fact for
    # a made-up item_id -- may still 404/no-op on the fake id, that's a
    # different, expected failure mode, not a 403; proves the role check
    # passed and a downstream check took over).
    resolve_attempt = client.post(
        f"/piles/{pile_id}/resolve",
        json={"item_id": "00000000-0000-0000-0000-000000000000", "item_type": "conflict", "decision": "rejected"},
        headers=headers,
    )
    assert resolve_attempt.status_code != 403


def test_reviewer_can_cancel_own_jobs_viewer_cannot():
    """Job cancellation checks ownership FIRST (same not-403-for-strangers
    pattern as require_pile_access), then role -- so to isolate the role
    check itself, each key here cancels a job it actually owns."""
    reviewer_key, reviewer_owner = _make_key("rbac-reviewer-jobs", role="reviewer")
    viewer_key, viewer_owner = _make_key("rbac-viewer-jobs", role="viewer")
    with repo.get_conn() as conn:
        viewer_job_id = repo.enqueue_job(
            conn, "ingest_document", {"filename": "x.txt"}, trace_id="00000000-0000-0000-0000-000000000000",
            owner_id=viewer_owner,
        )
        reviewer_job_id = repo.enqueue_job(
            conn, "ingest_document", {"filename": "x.txt"}, trace_id="00000000-0000-0000-0000-000000000000",
            owner_id=reviewer_owner,
        )

    # Viewer owns this job but lacks the role to cancel it -- 403, not 404.
    viewer_attempt = client.post(f"/jobs/{viewer_job_id}/cancel", headers={"X-API-Key": viewer_key})
    assert viewer_attempt.status_code == 403

    reviewer_attempt = client.post(f"/jobs/{reviewer_job_id}/cancel", headers={"X-API-Key": reviewer_key})
    assert reviewer_attempt.status_code == 200
    assert reviewer_attempt.json()["cancellation_requested"] is True


def test_job_cancellation_still_404s_a_stranger_regardless_of_role():
    """Ownership isolation is unchanged by RBAC: even an admin-role key
    gets a 404 (not 403) trying to cancel a job it doesn't own -- role
    permissiveness never substitutes for actually owning the resource."""
    admin_key, _ = _make_key("rbac-admin-stranger", role="admin")
    _, other_owner = _make_key("rbac-someone-elses-job", role="admin")
    with repo.get_conn() as conn:
        job_id = repo.enqueue_job(
            conn, "ingest_document", {"filename": "x.txt"}, trace_id="00000000-0000-0000-0000-000000000000",
            owner_id=other_owner,
        )
    r = client.post(f"/jobs/{job_id}/cancel", headers={"X-API-Key": admin_key})
    assert r.status_code == 404


def test_admin_can_do_everything_a_viewer_and_reviewer_can_plus_ingest():
    raw_key, owner_id = _make_key("rbac-admin", role="admin")
    headers = {"X-API-Key": raw_key}

    create = client.post("/piles", params={"name": "admin test pile"}, headers=headers)
    assert create.status_code == 200
    pile_id = create.json()["pile_id"]

    ingest = client.post(
        "/ingest", json={"pile_id": pile_id, "filename": "x.txt", "raw_text": "Beneficiary: Test Person"}, headers=headers,
    )
    assert ingest.status_code == 200


def test_role_check_never_bypasses_tenant_ownership_isolation():
    """The actual guarantee this round has to preserve: an admin-role key
    for tenant A still cannot touch tenant B's pile -- role is layered on
    top of, never instead of, ownership. require_pile_access still 404s
    first regardless of how permissive the caller's role is."""
    admin_a_key, admin_a_owner = _make_key("rbac-tenant-a-admin", role="admin")
    admin_b_key, admin_b_owner = _make_key("rbac-tenant-b-admin", role="admin")
    with repo.get_conn() as conn:
        tenant_b_pile = repo.create_pile(conn, "tenant B's private pile", admin_b_owner)

    cross_tenant_attempt = client.post(
        "/ingest",
        json={"pile_id": tenant_b_pile, "filename": "x.txt", "raw_text": "snooping attempt"},
        headers={"X-API-Key": admin_a_key},
    )
    assert cross_tenant_attempt.status_code == 404  # not 403 -- ownership check fires first, same as before RBAC


def test_default_role_for_keys_created_without_explicit_role_is_admin():
    """Backward compatibility: every pre-RBAC caller of create_api_key
    (scripts, other tests) didn't pass a role -- they must keep working
    exactly as before, with full access."""
    raw_key, key_hash = auth.generate_api_key()
    with repo.get_conn() as conn:
        owner_id = repo.create_api_key(conn, "rbac-default-role-test", key_hash)  # no role kwarg
        role = conn.execute("SELECT role FROM api_keys WHERE id = %s", (owner_id,)).fetchone()["role"]
    assert role == "admin"


def test_unknown_role_value_in_db_fails_closed_not_open():
    """If a key somehow has a role value outside the known set (a manual
    DB edit, a future migration bug), require_role must deny rather than
    silently allow -- ROLE_RANK.get(..., -1) ensures any unrecognized
    string ranks below even 'viewer'."""
    raw_key, owner_id = _make_key("rbac-unknown-role", role="admin")
    with repo.get_conn() as conn:
        conn.execute("UPDATE api_keys SET role = 'not_a_real_role' WHERE id = %s", (owner_id,))

    r = client.post("/piles", params={"name": "should be blocked"}, headers={"X-API-Key": raw_key})
    assert r.status_code == 403
