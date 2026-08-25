"""
#8: Structured observability / tracing.

Previously the only "observability" was run_stages rows written after
the fact -- functional for cost/status accounting, but not something you
could grep a live incident with, and with no way to correlate a single
request/job across the API layer, the graph, and the worker process that
actually executed it.

This module gives every request/job a trace_id (a UUID, not a counter --
safe to generate independently in multiple processes with no collision
risk) that is:
  1. attached to every structured log line emitted while handling it
     (via contextvars, so nodes/repository code don't need to thread a
     trace_id parameter through every function signature)
  2. persisted onto audit_events.trace_id and jobs.trace_id, so a DB
     query and a log grep can be joined on the same id

Deliberately NOT OpenTelemetry: no OTel collector is reachable in this
sandbox's network allowlist, and adding the SDK without anywhere to
export to would be observability theater. What's here is real and
runnable everywhere: structured (JSON) logs with genuine correlation
IDs, which is also exactly what OTel spans would carry as attributes --
swapping in a real OTel exporter later is an additive change to
_emit(), not a rearchitecture.
"""
from __future__ import annotations

import contextvars
import json
import logging
import sys
import time
import uuid

_trace_id_var: contextvars.ContextVar[str | None] = contextvars.ContextVar("trace_id", default=None)

_logger = logging.getLogger("doctask")
_logger.setLevel(logging.INFO)
if not _logger.handlers:
    _handler = logging.StreamHandler(sys.stdout)
    _handler.setFormatter(logging.Formatter("%(message)s"))  # message IS the JSON line
    _logger.addHandler(_handler)
    _logger.propagate = False


def new_trace_id() -> str:
    return str(uuid.uuid4())


def set_trace_id(trace_id: str) -> contextvars.Token:
    """Sets the trace id for the current execution context (a request,
    or a worker's handling of one job) and returns a reset token -- call
    reset_trace_id(token) in a finally block so it doesn't leak into
    whatever this thread/task handles next."""
    return _trace_id_var.set(trace_id)


def reset_trace_id(token: contextvars.Token) -> None:
    _trace_id_var.reset(token)


def current_trace_id() -> str | None:
    return _trace_id_var.get()


def log(event: str, **fields) -> None:
    """Emits one structured JSON log line. Always includes trace_id (from
    context, if set) and a wall-clock timestamp. Usage:
        observability.log("job_started", job_type="ingest_document", job_id=job_id)
    produces:
        {"ts": "...", "trace_id": "...", "event": "job_started", "job_type": "...", "job_id": "..."}
    """
    record = {
        "ts": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "trace_id": current_trace_id(),
        "event": event,
        **fields,
    }
    _logger.info(json.dumps(record, default=str))


class trace_scope:
    """Context manager wrapping set_trace_id/reset_trace_id, for the
    common case of 'this whole block of work belongs to one trace'.
    Generates a new trace_id if none is supplied."""

    def __init__(self, trace_id: str | None = None):
        self.trace_id = trace_id or new_trace_id()
        self._token = None

    def __enter__(self) -> str:
        self._token = set_trace_id(self.trace_id)
        return self.trace_id

    def __exit__(self, exc_type, exc, tb):
        reset_trace_id(self._token)
        return False
