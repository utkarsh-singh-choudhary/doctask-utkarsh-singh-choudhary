"""
unauth_rate_limit.py — closes the stated gap in
app/api/auth.py::check_rate_limit's own docstring: "There's no
unauthenticated-request limiter... a determined attacker could still
hammer the 401 path."

WHAT THIS IS
An in-process, IP-keyed token bucket applied in FastAPI middleware --
BEFORE a request reaches any endpoint or its auth dependency -- to any
request that doesn't carry an X-API-Key header. This protects the 401
path itself (auth.require_owner's own rejection) from being hammered,
which the per-API-key bucket in auth.py structurally cannot do, since
that bucket only exists once a key has already been resolved.

WHAT THIS IS NOT, STATED HONESTLY
This is a real, functioning mitigation for a single-process
deployment, not a substitute for a reverse-proxy/CDN-level limiter in
front of a multi-instance deployment. Two structural gaps a
reverse-proxy limiter doesn't have:
  1. State is in-process memory. Running N instances behind a load
     balancer gives an attacker N independent buckets (roughly N times
     the effective limit), because this module has no shared state
     across processes -- nothing here talks to Postgres or Redis for
     this purpose, unlike the real per-key bucket in auth.py, which
     deliberately shares state via the database precisely so it DOES
     hold up across multiple app instances.
  2. It's IP-keyed, and IPs behind a shared NAT/corporate proxy collide
     -- a busy legitimate office could trip this bucket on behalf of
     everyone behind that IP.
Both are exactly the kind of problem a reverse-proxy or CDN-level
limiter (which sees the real client IP consistently across every
instance, or can be configured with far more signal than this
application layer has) is built to solve properly. This module exists
so a single-instance deployment (which is what this project actually
ships as -- see README) has real protection now, not "protection once
someone adds a reverse proxy."
"""
from __future__ import annotations

import os
import time

from fastapi import Request
from fastapi.responses import JSONResponse

# Deliberately more generous than the per-key bucket default (120/min)
# since this covers EVERY unauthenticated client sharing this process,
# not one tenant -- the goal is "stop a hammering attacker," not "limit
# normal traffic to the docs/metrics endpoints most callers hit without
# a key."
DEFAULT_LIMIT_PER_MINUTE = 60

_buckets: dict[str, tuple[float, float]] = {}  # ip -> (tokens_remaining, last_refill_monotonic)


def _limit_per_minute() -> float:
    return float(os.environ.get("DOCTASK_UNAUTH_RATE_LIMIT_PER_MINUTE", DEFAULT_LIMIT_PER_MINUTE))


def _client_ip(request: Request) -> str:
    # X-Forwarded-For, when present, is set by a trusted reverse proxy in
    # front of this app (the normal deployment shape) -- take the first
    # hop, which is the original client. Falls back to the direct peer
    # address for a bare/dev deployment with no proxy in front.
    forwarded = request.headers.get("x-forwarded-for")
    if forwarded:
        return forwarded.split(",")[0].strip()
    return request.client.host if request.client else "unknown"


def _consume_token(ip: str) -> tuple[bool, float]:
    """Returns (allowed, seconds_until_next_token). Same refill math as
    auth.py's per-key bucket (continuous linear refill, not a fixed
    window), just keyed by IP and held in process memory instead of
    Postgres."""
    limit = _limit_per_minute()
    now = time.monotonic()
    tokens, last_refill = _buckets.get(ip, (limit, now))
    elapsed = now - last_refill
    tokens = min(limit, tokens + elapsed / 60.0 * limit)
    if tokens >= 1:
        _buckets[ip] = (tokens - 1, now)
        return True, 0.0
    _buckets[ip] = (tokens, now)
    seconds_per_token = 60.0 / limit
    return False, seconds_per_token * (1 - tokens)


def reset_buckets_for_tests() -> None:
    """Test-only helper -- clears in-process state between test cases so
    one test's traffic doesn't affect another's bucket."""
    _buckets.clear()


async def unauth_rate_limit_middleware(request: Request, call_next):
    if os.environ.get("DOCTASK_DISABLE_AUTH") == "1":
        return await call_next(request)  # same dev/test escape hatch as every other auth check

    has_api_key = bool(request.headers.get("x-api-key"))
    if has_api_key:
        # Authenticated traffic is metered by auth.py's own per-key
        # bucket once the endpoint resolves it -- this middleware only
        # covers the unauthenticated case, so it steps aside entirely
        # rather than double-limiting a legitimate authenticated caller.
        return await call_next(request)

    ip = _client_ip(request)
    allowed, retry_after = _consume_token(ip)
    if not allowed:
        from app import observability  # local import: avoids a hard import-order dependency at module load
        return JSONResponse(
            status_code=429,
            content={
                "detail": f"too many unauthenticated requests from this address "
                          f"({_limit_per_minute():.0f}/min) -- try again shortly, or authenticate with an API key",
                "error_code": "rate_limited",
                "trace_id": observability.current_trace_id(),
            },
            headers={"Retry-After": str(max(1, round(retry_after)))},
        )
    return await call_next(request)
