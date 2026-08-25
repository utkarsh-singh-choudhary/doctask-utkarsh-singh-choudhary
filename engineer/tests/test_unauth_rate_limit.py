"""
Proves the unauthenticated-request rate limiter is real: a burst of
keyless requests genuinely gets 429'd, an API-key-bearing request is
never touched by this layer (it's metered by auth.py's own per-key
bucket instead), the bucket refills over real wall-clock time, and the
429 response still carries a real trace_id (proving middleware
ordering is correct -- this layer runs after trace_id_middleware, not
before it). Deliberately never sets DOCTASK_DISABLE_AUTH, same pattern
as test_rate_limiting.py.
"""
import os
import time

import psycopg
import pytest
from fastapi.testclient import TestClient

from app.api import unauth_rate_limit
from app.api.main import app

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
def _auth_enabled_and_clean_buckets(monkeypatch):
    monkeypatch.delenv("DOCTASK_DISABLE_AUTH", raising=False)
    unauth_rate_limit.reset_buckets_for_tests()
    yield
    unauth_rate_limit.reset_buckets_for_tests()


def test_unauthenticated_burst_gets_rate_limited(monkeypatch):
    monkeypatch.setenv("DOCTASK_UNAUTH_RATE_LIMIT_PER_MINUTE", "3")
    # No X-API-Key header on any of these -- hits the unauthenticated path.
    responses = [client.get("/metrics") for _ in range(3)]
    assert all(r.status_code == 200 for r in responses)

    limited = client.get("/metrics")
    assert limited.status_code == 429
    assert "Retry-After" in limited.headers
    assert limited.json()["error_code"] == "rate_limited"


def test_429_body_carries_a_real_trace_id():
    """Proves middleware ordering: this layer runs AFTER
    trace_id_middleware sets the trace_id in contextvars, so a
    rate-limited response is still correlated like every other
    response, not a bare/unlinked error."""
    import os as _os
    _os.environ["DOCTASK_UNAUTH_RATE_LIMIT_PER_MINUTE"] = "1"
    try:
        client.get("/metrics")  # consume the single token
        limited = client.get("/metrics")
        assert limited.status_code == 429
        assert limited.json()["trace_id"] is not None
        assert limited.json()["trace_id"] == limited.headers["X-Trace-Id"]
    finally:
        _os.environ.pop("DOCTASK_UNAUTH_RATE_LIMIT_PER_MINUTE", None)


def test_api_key_bearing_requests_are_never_touched_by_this_layer(monkeypatch):
    """A caller WITH a key can burst past the unauthenticated bucket's
    tiny limit entirely -- this layer explicitly steps aside for them,
    since they're metered by the real per-key bucket in auth.py instead
    (proven separately in test_rate_limiting.py)."""
    monkeypatch.setenv("DOCTASK_UNAUTH_RATE_LIMIT_PER_MINUTE", "1")
    headers = {"X-API-Key": "dtk_this_key_does_not_need_to_be_valid_for_this_layer"}
    # More requests than the unauthenticated limit would ever allow --
    # every one of them reaches the endpoint (which then 401s on the
    # invalid key, a DIFFERENT layer entirely) rather than 429ing here.
    responses = [client.get("/metrics", headers=headers) for _ in range(5)]
    assert all(r.status_code != 429 for r in responses)


def test_bucket_is_per_ip_not_global(monkeypatch):
    monkeypatch.setenv("DOCTASK_UNAUTH_RATE_LIMIT_PER_MINUTE", "2")
    headers_a = {"X-Forwarded-For": "203.0.113.10"}
    headers_b = {"X-Forwarded-For": "203.0.113.20"}

    a1 = client.get("/metrics", headers=headers_a)
    a2 = client.get("/metrics", headers=headers_a)
    a3 = client.get("/metrics", headers=headers_a)  # exhausts IP A's bucket
    assert [a1.status_code, a2.status_code] == [200, 200]
    assert a3.status_code == 429

    # IP B's bucket is untouched by A's traffic.
    b1 = client.get("/metrics", headers=headers_b)
    assert b1.status_code == 200


def test_bucket_refills_over_real_wall_clock_time(monkeypatch):
    monkeypatch.setenv("DOCTASK_UNAUTH_RATE_LIMIT_PER_MINUTE", "60")  # 1 token/sec
    headers = {"X-Forwarded-For": "203.0.113.99"}
    for _ in range(60):
        r = client.get("/metrics", headers=headers)
    assert r.status_code == 200
    exhausted = client.get("/metrics", headers=headers)
    assert exhausted.status_code == 429

    time.sleep(1.1)  # real sleep -- proves refill isn't mocked
    recovered = client.get("/metrics", headers=headers)
    assert recovered.status_code == 200


def test_disable_auth_env_var_also_disables_this_limiter(monkeypatch):
    monkeypatch.setenv("DOCTASK_DISABLE_AUTH", "1")
    monkeypatch.setenv("DOCTASK_UNAUTH_RATE_LIMIT_PER_MINUTE", "1")
    responses = [client.get("/metrics") for _ in range(10)]
    assert all(r.status_code == 200 for r in responses)  # same dev/test escape hatch as everywhere else
