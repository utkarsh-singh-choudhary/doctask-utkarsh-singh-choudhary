"""
Minimal multi-tenant auth: every caller presents an API key
(X-API-Key header), every pile belongs to exactly one key's owner, and
every pile-scoped endpoint checks that the caller's key owns the pile
before doing anything else.

Deliberately minimal, and the scope is stated honestly rather than
oversold: this is bearer-token tenant isolation plus a per-key token
bucket, not a full identity system. No user accounts, no per-endpoint
permission scopes beyond "owns this pile or doesn't", no key rotation
UI. Good enough that one tenant's data is never reachable by another
tenant's key, and that no single key can overwhelm the service -- not
yet good enough for a public multi-org SaaS launch. See README "What
we cut, and why" for what's still missing.
"""
from __future__ import annotations

import hashlib
import os
import secrets

from fastapi import Header, HTTPException


def hash_key(raw_key: str) -> str:
    return hashlib.sha256(raw_key.encode("utf-8")).hexdigest()


def generate_api_key() -> tuple[str, str]:
    """Returns (raw_key, key_hash). The raw key is shown to the caller
    exactly once, at creation time -- only the hash is ever stored."""
    raw_key = "dtk_" + secrets.token_urlsafe(32)
    return raw_key, hash_key(raw_key)


def resolve_owner(conn, raw_key: str | None) -> str | None:
    """Same lookup as require_owner, but returns None on failure instead
    of raising an HTTPException -- for non-HTTP callers (the MCP server)
    that need to report the failure through their own error shape."""
    if os.environ.get("DOCTASK_DISABLE_AUTH") == "1":
        return None
    if not raw_key:
        return None
    row = conn.execute(
        "SELECT id FROM api_keys WHERE key_hash = %s AND revoked_at IS NULL",
        (hash_key(raw_key),),
    ).fetchone()
    return str(row["id"]) if row else None


def pile_is_accessible(conn, pile_id: str, owner_id: str | None) -> bool:
    """Non-raising version of require_pile_access, for the MCP server's
    own error-shape handling."""
    if os.environ.get("DOCTASK_DISABLE_AUTH") == "1":
        return True
    row = conn.execute("SELECT owner_id FROM piles WHERE id = %s", (pile_id,)).fetchone()
    return bool(row) and str(row["owner_id"]) == owner_id


def require_owner(conn, x_api_key: str | None = Header(default=None, alias="X-API-Key")) -> str | None:
    """FastAPI dependency: resolves the caller's API key to an owner_id,
    or raises 401. DOCTASK_DISABLE_AUTH=1 is an explicit, loud opt-out
    for local dev/testing (used by the existing offline test suite,
    which predates auth and shouldn't need every test rewritten to
    mint a key) -- never set in a real deployment. Returns None in that
    mode rather than a fake id, so pile.owner_id stays NULL (no
    dangling foreign key) and require_pile_access's own
    DOCTASK_DISABLE_AUTH check is what actually skips the ownership
    comparison."""
    if os.environ.get("DOCTASK_DISABLE_AUTH") == "1":
        return None
    if not x_api_key:
        raise HTTPException(status_code=401, detail="missing X-API-Key header")
    row = conn.execute(
        "SELECT id FROM api_keys WHERE key_hash = %s AND revoked_at IS NULL",
        (hash_key(x_api_key),),
    ).fetchone()
    if not row:
        raise HTTPException(status_code=401, detail="invalid or revoked API key")
    return str(row["id"])


def require_pile_access(conn, pile_id: str, owner_id: str) -> None:
    """Raises 404 (not 403) if the pile doesn't exist OR belongs to a
    different owner -- deliberately not distinguishing the two, so a
    caller can't use this endpoint to enumerate other tenants' pile
    ids by observing a 403-vs-404 difference."""
    if os.environ.get("DOCTASK_DISABLE_AUTH") == "1":
        return
    row = conn.execute("SELECT owner_id FROM piles WHERE id = %s", (pile_id,)).fetchone()
    if not row or str(row["owner_id"]) != owner_id:
        raise HTTPException(status_code=404, detail="pile not found")


def check_rate_limit(conn, owner_id: str | None) -> None:
    """Token-bucket rate limit, enforced per API key, atomically in a
    single Postgres UPDATE ... FROM statement -- the refill-and-consume
    decision happens under that row's implicit lock, so two concurrent
    requests on the same key can't both read 'tokens >= 1' and both
    proceed (the classic check-then-act race a naive read-then-write
    version would have). Raises 429 with a Retry-After hint once the
    bucket is empty.

    DOCTASK_DISABLE_AUTH=1 also disables rate limiting (same dev/test
    escape hatch as auth itself) since owner_id is None in that mode and
    there's no api_keys row to meter against.

    Known limitation, stated honestly: this meters per API key only.
    There's no unauthenticated-request limiter (every unauthenticated
    request 401s before reaching this function, which is itself a
    natural ceiling, but a determined attacker could still hammer the
    401 path -- a reverse-proxy-level limiter is the real fix for that,
    out of scope for an application-level change)."""
    if os.environ.get("DOCTASK_DISABLE_AUTH") == "1" or owner_id is None:
        return
    row = conn.execute(
        """
        UPDATE api_keys
        SET tokens_remaining = sub.new_tokens - (sub.new_tokens >= 1)::int,
            last_refill = now()
        FROM (
            SELECT id,
                   LEAST(
                       rate_limit_per_minute::float,
                       tokens_remaining + EXTRACT(EPOCH FROM (now() - last_refill)) / 60.0 * rate_limit_per_minute
                   ) AS new_tokens,
                   rate_limit_per_minute
            FROM api_keys WHERE id = %s
        ) sub
        WHERE api_keys.id = sub.id
        RETURNING (sub.new_tokens >= 1) AS allowed, sub.rate_limit_per_minute AS limit_per_minute
        """,
        (owner_id,),
    ).fetchone()
    if row is None:
        return  # key was deleted between require_owner and here -- let the pile check 404 instead
    if not row["allowed"]:
        seconds_per_token = 60.0 / row["limit_per_minute"]
        raise HTTPException(
            status_code=429,
            detail=f"rate limit exceeded ({row['limit_per_minute']}/min) -- try again shortly",
            headers={"Retry-After": str(max(1, round(seconds_per_token)))},
        )
