"""
Proves the auth/multi-tenancy fix for real: two different tenants, each
with their own real API key (minted through the real create_api_key
path, hashed the real way), can never see or touch each other's piles
-- and a request with no key or a garbage key is rejected outright.
Deliberately does NOT set DOCTASK_DISABLE_AUTH, unlike every other test
in this suite -- this file exists specifically to prove auth is on.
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
    # This file's whole purpose is proving auth is genuinely enforced --
    # unlike every other test file, it must never run with the
    # DOCTASK_DISABLE_AUTH escape hatch active, including when the
    # surrounding shell/CI environment sets it for the rest of the suite.
    monkeypatch.delenv("DOCTASK_DISABLE_AUTH", raising=False)


@pytest.fixture
def two_tenants(monkeypatch):
    monkeypatch.delenv("DOCTASK_DISABLE_AUTH", raising=False)
    with repo.get_conn() as conn:
        raw_a, hash_a = auth.generate_api_key()
        raw_b, hash_b = auth.generate_api_key()
        owner_a = repo.create_api_key(conn, "Tenant A LLP", hash_a)
        owner_b = repo.create_api_key(conn, "Tenant B LLP", hash_b)
    return {"a": {"key": raw_a, "owner_id": owner_a}, "b": {"key": raw_b, "owner_id": owner_b}}


def test_no_api_key_is_rejected():
    resp = client.post("/piles", params={"name": "no-key-test"})
    assert resp.status_code == 401


def test_garbage_api_key_is_rejected():
    resp = client.post("/piles", params={"name": "garbage-key-test"}, headers={"X-API-Key": "not-a-real-key"})
    assert resp.status_code == 401


def test_tenant_cannot_read_another_tenants_pile(two_tenants):
    headers_a = {"X-API-Key": two_tenants["a"]["key"]}
    headers_b = {"X-API-Key": two_tenants["b"]["key"]}

    ingest_resp = client.post("/ingest", json={
        "pile_name": "tenant-a-case",
        "filename": "doc.txt",
        "raw_text": "Employer: Tenant A Only Corp\n",
    }, headers=headers_a)
    assert ingest_resp.status_code == 200
    pile_id = ingest_resp.json()["pile_id"]

    # Owner can read their own pile.
    own_read = client.get(f"/piles/{pile_id}/register", headers=headers_a)
    assert own_read.status_code == 200

    # A different real tenant, with a real valid key, gets a 404 -- not
    # a 403 (see auth.require_pile_access: never confirm the pile
    # exists to a caller who doesn't own it) and not the data.
    cross_tenant_read = client.get(f"/piles/{pile_id}/register", headers=headers_b)
    assert cross_tenant_read.status_code == 404

    cross_tenant_pending = client.get(f"/piles/{pile_id}/pending", headers=headers_b)
    assert cross_tenant_pending.status_code == 404

    cross_tenant_resolve = client.post(
        f"/piles/{pile_id}/resolve",
        json={"item_id": "00000000-0000-0000-0000-000000000000", "item_type": "update", "decision": "approved"},
        headers=headers_b,
    )
    assert cross_tenant_resolve.status_code == 404


def test_ingesting_against_someone_elses_pile_id_is_rejected(two_tenants):
    headers_a = {"X-API-Key": two_tenants["a"]["key"]}
    headers_b = {"X-API-Key": two_tenants["b"]["key"]}

    ingest_resp = client.post("/ingest", json={
        "pile_name": "tenant-a-second-case",
        "filename": "doc.txt",
        "raw_text": "Employer: Another Tenant A Corp\n",
    }, headers=headers_a)
    pile_id = ingest_resp.json()["pile_id"]

    # Tenant B tries to append a document to tenant A's pile_id directly.
    hijack_attempt = client.post("/ingest", json={
        "pile_id": pile_id,
        "filename": "hijack.txt",
        "raw_text": "Employer: Hijacked\n",
    }, headers=headers_b)
    assert hijack_attempt.status_code == 404
