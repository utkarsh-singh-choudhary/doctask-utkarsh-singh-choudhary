"""
#15: proves revoke_api_key and the rotate_api_key.py script genuinely
work -- a revoked key stops authenticating, rotation mints a working
replacement with the same role/label, and the old key from a rotation
is provably dead afterward.
"""
import os
import subprocess
import sys
from pathlib import Path

import psycopg
import pytest

from app.api import auth
from app.db import repository as repo

DB_DSN = os.environ.get("DOCTASK_DB_DSN", "postgresql://doctask:doctask@localhost:5432/doctask")
ENGINEER_ROOT = Path(__file__).resolve().parent.parent


def _db_available() -> bool:
    try:
        with psycopg.connect(DB_DSN, connect_timeout=2):
            return True
    except Exception:
        return False


pytestmark = pytest.mark.skipif(not _db_available(), reason="Postgres not reachable")


@pytest.fixture(autouse=True)
def _auth_enabled(monkeypatch):
    """resolve_owner/revoke are meaningless with DOCTASK_DISABLE_AUTH=1
    (resolve_owner always returns None in that mode by design) -- same
    pattern as test_rate_limiting.py."""
    monkeypatch.delenv("DOCTASK_DISABLE_AUTH", raising=False)


def test_revoke_api_key_stops_it_from_resolving():
    raw_key, key_hash = auth.generate_api_key()
    with repo.get_conn() as conn:
        key_id = repo.create_api_key(conn, "revoke-test", key_hash)
        assert auth.resolve_owner(conn, raw_key) == key_id

        revoked = repo.revoke_api_key(conn, key_id)
        assert revoked is True
        assert auth.resolve_owner(conn, raw_key) is None  # no longer resolves


def test_revoking_an_already_revoked_key_returns_false():
    raw_key, key_hash = auth.generate_api_key()
    with repo.get_conn() as conn:
        key_id = repo.create_api_key(conn, "double-revoke-test", key_hash)
        assert repo.revoke_api_key(conn, key_id) is True
        assert repo.revoke_api_key(conn, key_id) is False  # already gone, nothing to do


def test_revoking_nonexistent_key_returns_false():
    with repo.get_conn() as conn:
        assert repo.revoke_api_key(conn, "00000000-0000-0000-0000-000000000000") is False


def test_rotate_script_mints_working_replacement_and_kills_old_key():
    """Runs the ACTUAL script as a subprocess (not a reimplementation of
    its logic) against the real test DB, then proves both halves of the
    contract with real auth.resolve_owner calls: new key works, old key
    is dead, role/label carried over correctly."""
    raw_key, key_hash = auth.generate_api_key()
    with repo.get_conn() as conn:
        old_key_id = repo.create_api_key(conn, "rotation-e2e-test", key_hash, role="reviewer")
        assert auth.resolve_owner(conn, raw_key) == old_key_id

    result = subprocess.run(
        [sys.executable, str(ENGINEER_ROOT / "scripts" / "rotate_api_key.py"), old_key_id],
        capture_output=True, text=True, cwd=str(ENGINEER_ROOT),
        env={**os.environ, "DOCTASK_DB_DSN": DB_DSN},
    )
    assert result.returncode == 0, result.stderr
    assert "Rotated key" in result.stdout

    new_raw_key = None
    for line in result.stdout.splitlines():
        stripped = line.strip()
        if stripped.startswith("dtk_"):
            new_raw_key = stripped
    assert new_raw_key is not None, f"could not find new raw key in output:\n{result.stdout}"

    with repo.get_conn() as conn:
        # Old key is dead.
        assert auth.resolve_owner(conn, raw_key) is None
        # New key works and carried over the role/label.
        new_owner_id = auth.resolve_owner(conn, new_raw_key)
        assert new_owner_id is not None
        assert new_owner_id != old_key_id
        row = conn.execute("SELECT owner_label, role FROM api_keys WHERE id = %s", (new_owner_id,)).fetchone()
        assert row["owner_label"] == "rotation-e2e-test"
        assert row["role"] == "reviewer"


def test_rotate_script_refuses_an_already_revoked_key():
    raw_key, key_hash = auth.generate_api_key()
    with repo.get_conn() as conn:
        key_id = repo.create_api_key(conn, "rotate-revoked-test", key_hash)
        repo.revoke_api_key(conn, key_id)

    result = subprocess.run(
        [sys.executable, str(ENGINEER_ROOT / "scripts" / "rotate_api_key.py"), key_id],
        capture_output=True, text=True, cwd=str(ENGINEER_ROOT),
        env={**os.environ, "DOCTASK_DB_DSN": DB_DSN},
    )
    assert result.returncode != 0
    assert "already revoked" in result.stderr
