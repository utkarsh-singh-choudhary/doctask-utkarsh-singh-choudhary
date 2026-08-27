# Task 4 — One-Page Write-Up (Engineering Track)

## What I Built

I built **Immigration Case Intelligence**, an agentic document-pile system that turns a growing set of case documents — petition letters, RFE notices/responses, support letters, and employment verification letters — into one live, grounded Case Register per client. The register remains current as new documents arrive.

**Pipeline:** intake → classify → extract → reconcile → check_rules → approve → commit

The pipeline is orchestrated with LangGraph using a Postgres-backed checkpointer for genuine kill-and-resume behavior. Postgres + pgvector provide the persistence and retrieval layer, while REST (FastAPI) and MCP expose the system through the same repository code, avoiding two implementations that could drift apart.

The build went through a full external 15-item engineering review. Every item is now closed — either built and tested or documented as an explicit, named trade-off. The current suite has 123 tests passing, verified against a real Postgres instance rather than mocks, with a real worker process, real Tesseract OCR, and a real jsdom-driven frontend click-through.

## The Decisions I Made

**Human-gated, not human-blocking.**

Conflicts and rule findings pause for approval; uncontested facts commit automatically. The gate is enforced at the API layer, not merely implied by the UI, so it also holds for MCP and machine callers.

**Confidence that is checked, not asserted.**

Extraction runs twice: once on the raw text and once on a lightly perturbed variant. Confidence is boosted only when both runs agree. This targets the actual failure mode encountered in the project — a regex extractor that was fragile to phrasing — rather than claiming calibration against ground truth that I do not have.

**Postgres over a message broker.**

Async jobs use `SELECT ... FOR UPDATE SKIP LOCKED` on a Postgres table instead of introducing Kafka or RabbitMQ. This removes one operational dependency at the cost of a Postgres-scale throughput ceiling. That limitation is explicit rather than hidden.

## What I Deliberately Cut

**A second, independently maintained "human path" API.**

REST and MCP intentionally call the same core functions. Duplicating them had already hidden a real bug, described below.

**OpenTelemetry SDK.**

Structured JSON logs with a `trace_id` propagated through contextvars provide correlation IDs without the additional dependency weight at this stage.

**Independent confidence calibration against labeled ground truth.**

Dual-run agreement is a real, tested signal, but it is agreement — not calibration against a labeled dataset I do not have.

## Honest Results

**123/123 tests passing.**

This includes true concurrent-thread race tests, not just sequential isolation checks, against a real Postgres checkpointer, plus a real OCR pass on a synthetic scanned PDF achieving 94.8% confidence.

**Kill/resume proven with real OS processes.**

`os._exit` is triggered mid-run, and execution resumes from a fresh process using the LangGraph `thread_id`. The one remaining crash-window edge case is explicitly documented below.

**Concurrency proven twice.**

A deterministic advisory-lock test and a live HTTP probe against a running server both demonstrate correct 409-and-retry behavior.

**Review UI is real-verified.**

A jsdom harness loads the unmodified `index.html`, clicks all six tabs, submits a real ingest, and confirms that the Register tab reflects a real API response. A GUI browser is not reachable in this environment, so pixel-level browser behavior remains outside the verification boundary.

## What Broke — Found Through Real Testing

**Classification-escalation misrouting bug.**

Every ingest, regardless of confidence, was reported as `awaiting_human_classification`. The code was checking whether the graph had paused at all rather than whether it had paused specifically at the classification step. The issue was found when running the full suite outside the bootstrap's narrower default, fixed, and re-verified three times for flakiness.

**Double-execution bug.**

Moving the interrupt point caused `reconcile` and `check_rules` to run once with empty default context and again with real context. The problem became visible through stage-level cost tracking. The pause point was moved earlier so the orchestrator, rather than the graph, owns those two steps.

**Worker bug.**

The async worker was unconditionally changing a cancelled job's status back to `done`. This was fixed so cancellation state is preserved.

**Middleware-ordering bug.**

Starlette applies the last-registered middleware first, contrary to my assumption. This caused `trace_id` to disappear from rate-limited 429 responses until the registration order was corrected.

**Honest, still-open edge case.**

If the process dies in the narrow window between a step finishing and its checkpoint being persisted, the side-effect-free `intake` node may replay once on resume. No side-effecting work — facts or register writes — has been lost or duplicated in testing because those operations occur only after graph completion. However, this is not perfect exactly-once semantics at every possible crash point, and I do not claim otherwise.

## What I Hardened After the First Pass

A full external review identified 15 production-readiness gaps. All 15 are now closed:

**Reliability.**

Asynchronous job/worker architecture with dead-letter handling, idempotency keys, document versioning, and real exponential-backoff provider fallback (Anthropic → OpenRouter).

**Trust.**

An immutable `audit_events` table protected by a database trigger that rejects UPDATE and DELETE — both tested by actually attempting them. RBAC roles are layered on top of tenant isolation rather than replacing it, and all errors use a consistent `{detail, error_code, trace_id}` envelope.

**Operability.**

Structured JSON logs with trace IDs; Prometheus `/metrics` with p50/p95/p99 latency computed server-side in Postgres so metrics survive restarts; OCR fallback for scanned documents; file-based and cloud-backed secrets with key rotation; and IP-keyed rate limiting for unauthenticated requests, explicitly scoped as single-instance-only.

## If I Had One More Week

I would add independent calibration of extraction confidence against a real labeled dataset. Dual-run agreement is a useful and tested proxy, but it is not ground truth.
