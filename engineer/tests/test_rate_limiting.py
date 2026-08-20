"""
Proves the per-API-key token-bucket rate limiter is real: a key with a
tiny bucket genuinely gets 429'd once exhausted, the response carries a
Retry-After hint, refill actually happens over real wall-clock time (no
mocked clock), and a *different* key is never affected by another
key's usage -- the bucket really is per-tenant, not global. Deliberately
never sets DOCTASK_DISABLE_AUTH, same as test_multi_tenant_isolation.py.
"""
import os
import time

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


def _make_key_with_limit(owner_label: str, limit_per_minute: int) -> tuple[str, str]:
    raw_key, key_hash = auth.generate_api_key()
    with repo.get_conn() as conn:
        owner_id = repo.create_api_key(conn, owner_label, key_hash)
        conn.execute(
            "UPDATE api_keys SET rate_limit_per_minute = %s, tokens_remaining = %s WHERE id = %s",
            (limit_per_minute, limit_per_minute, owner_id),
        )
    return raw_key, owner_id


def test_key_is_rejected_once_its_bucket_is_exhausted():
    raw_key, _ = _make_key_with_limit("rate-limit-test-tiny-bucket", limit_per_minute=2)
    headers = {"X-API-Key": raw_key}

    r1 = client.get("/metrics")  # unauthenticated, doesn't consume the bucket -- baseline
    assert r1.status_code == 200

    ok1 = client.post("/piles", params={"name": "a"}, headers=headers)
    ok2 = client.post("/piles", params={"name": "b"}, headers=headers)
    assert ok1.status_code == 200
    assert ok2.status_code == 200

    limited = client.post("/piles", params={"name": "c"}, headers=headers)
    assert limited.status_code == 429
    assert "Retry-After" in limited.headers
    assert "rate limit" in limited.json()["detail"].lower()


def test_bucket_refills_over_real_time():
    # A high per-minute rate means a fast per-second refill -- enough to
    # observe real refill within a test's patience without a fake clock.
    raw_key, _ = _make_key_with_limit("rate-limit-test-fast-refill", limit_per_minute=120)
    headers = {"X-API-Key": raw_key}
    with repo.get_conn() as conn:
        # Start the bucket empty so the very next request must wait on
        # real refill, not existing headroom.
        conn.execute(
            "UPDATE api_keys SET tokens_remaining = 0 WHERE key_hash = %s",
            (auth.hash_key(raw_key),),
        )

    immediately_limited = client.post("/piles", params={"name": "x"}, headers=headers)
    assert immediately_limited.status_code == 429

    time.sleep(1.1)  # 120/min = 2/sec refill rate -- >1 token should exist by now

    after_wait = client.post("/piles", params={"name": "y"}, headers=headers)
    assert after_wait.status_code == 200


def test_one_keys_usage_never_limits_a_different_key():
    exhausted_key, _ = _make_key_with_limit("rate-limit-test-tenant-exhausted", limit_per_minute=1)
    fresh_key, _ = _make_key_with_limit("rate-limit-test-tenant-fresh", limit_per_minute=1)

    ok = client.post("/piles", params={"name": "e1"}, headers={"X-API-Key": exhausted_key})
    assert ok.status_code == 200
    limited = client.post("/piles", params={"name": "e2"}, headers={"X-API-Key": exhausted_key})
    assert limited.status_code == 429

    # A completely different tenant's key, never used before, must not
    # be affected by the first tenant burning through its own bucket.
    unaffected = client.post("/piles", params={"name": "f1"}, headers={"X-API-Key": fresh_key})
    assert unaffected.status_code == 200
