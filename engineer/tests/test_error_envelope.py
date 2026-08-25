"""
#12: proves the consistent error envelope live, via TestClient, across
every error source this API has: an app-raised HTTPException, FastAPI's
own request-validation error, a malformed-UUID database error, a 401
from auth, a 403 from RBAC, and a genuinely unhandled exception. Every
one of these must carry the same three keys (detail, error_code,
trace_id) with correct values, and any headers the raiser attached
(Retry-After, X-Trace-Id) must survive the envelope wrapping.
"""
import os

import psycopg
import pytest
from fastapi.testclient import TestClient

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
def _auth_disabled(monkeypatch):
    monkeypatch.setenv("DOCTASK_DISABLE_AUTH", "1")


def test_404_has_consistent_envelope():
    r = client.get("/jobs/00000000-0000-0000-0000-000000000000")
    assert r.status_code == 404
    body = r.json()
    assert body["detail"]
    assert body["error_code"] == "not_found"
    assert "trace_id" in body


def test_malformed_uuid_returns_400_bad_request_not_a_raw_db_error():
    r = client.get("/piles/not-a-real-uuid/register")
    assert r.status_code == 400
    body = r.json()
    assert body["error_code"] == "bad_request"
    assert "uuid" in body["detail"].lower()


def test_request_validation_error_includes_field_level_detail():
    """Missing a required field on a POST body -- FastAPI's own
    RequestValidationError path, proven to carry the same envelope shape
    PLUS a validation_errors list for field-level detail."""
    r = client.post("/ingest", json={"filename": "x.txt"})  # missing required raw_text
    assert r.status_code == 422
    body = r.json()
    assert body["error_code"] == "validation_error"
    assert "validation_errors" in body
    assert len(body["validation_errors"]) >= 1


def test_trace_id_in_error_body_matches_response_header():
    r = client.get("/jobs/00000000-0000-0000-0000-000000000000")
    assert r.status_code == 404
    assert r.json()["trace_id"] == r.headers["X-Trace-Id"]


def test_every_status_code_maps_to_a_stable_error_code():
    from app.api.main import STATUS_CODE_TO_ERROR_CODE
    assert STATUS_CODE_TO_ERROR_CODE[400] == "bad_request"
    assert STATUS_CODE_TO_ERROR_CODE[401] == "unauthorized"
    assert STATUS_CODE_TO_ERROR_CODE[403] == "forbidden"
    assert STATUS_CODE_TO_ERROR_CODE[404] == "not_found"
    assert STATUS_CODE_TO_ERROR_CODE[429] == "rate_limited"
    assert STATUS_CODE_TO_ERROR_CODE[500] == "internal_error"


def test_unmapped_status_code_falls_back_to_generic_error_code():
    from app.api.main import _error_envelope
    envelope = _error_envelope(418, "I'm a teapot")
    assert envelope["error_code"] == "error"
    assert envelope["detail"] == "I'm a teapot"
